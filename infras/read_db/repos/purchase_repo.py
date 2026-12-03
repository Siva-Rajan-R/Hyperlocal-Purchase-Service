import re
from ..main import PURCHAESE_COLLECTION, PURCHASE_STATS_COLLECTION, SUPPLIER_STATS_COLLECTION
from ..models.purchase_model import PurchaseReadModel
from icecream import ic
from typing import List,Optional
from schemas.v1.purchase_schemas.request_schema import GetAllPurchaseSchemas,GetPurchaseByIdSchema,GetPurchaseByShopIdSchema,GetPurchaseByProductIdSchema,GetPurchaseBySupplierIdSchema





def _check_filter(data, attrs: tuple) -> bool:
    for attr in attrs:
        val = getattr(data, attr, None)
        if val is not None:
            if isinstance(val, str):
                return val.strip().lower() in ("true", "1", "yes")
            return bool(val)
    return False

def is_exclude_canceled(data) -> bool:
    return _check_filter(data, (
        'exclude_cancle', 'exclude_cancel', 'exclude_canceled', 'exclude_cancelled',
        'exclude_canceled_purchase', 'exclude_canceled_purchases', 'exclude_cancelled_purchases'
    ))

def is_exclude_draft(data) -> bool:
    return _check_filter(data, (
        'exclude_draft', 'exclude_drafts', 'exclude_draft_purchase', 'exclude_draft_purchases'
    ))

def is_exclude_not_paid(data) -> bool:
    return _check_filter(data, (
        'exclude_not_paid', 'exclude_unpaid', 'exclude_notpaid',
        'exclude_unpaid_purchase', 'exclude_unpaid_purchases',
        'exclude_not_paid_purchase', 'exclude_not_paid_purchases'
    ))

def is_exclude_paid(data) -> bool:
    return _check_filter(data, (
        'exclude_paid', 'exclude_completed_payment', 'exclude_paid_purchase',
        'exclude_paid_purchases', 'exclude_completed_purchase'
    ))

def is_exclude_partial_paid(data) -> bool:
    return _check_filter(data, (
        'exclude_partial_paid', 'exclude_partially_paid', 'exclude_partial',
        'exclude_partially', 'exclude_partial_paid_purchase', 'exclude_partially_paid_purchases'
    ))

def is_exclude_outstanding(data) -> bool:
    return _check_filter(data, (
        'exclude_outstanding', 'exclude_outstading', 'exclude_outstaitng',
        'exclude_outstanding_purchases', 'exclude_with_outstanding'
    ))

def is_exclude_non_outstanding(data) -> bool:
    return _check_filter(data, (
        'exclude_non_outstanding', 'exclude_non_outstating', 'exclude_no_outstanding',
        'exclude_without_outstanding', 'exclude_zero_outstanding'
    ))

def is_exclude_return(data) -> bool:
    return _check_filter(data, (
        'exclude_return', 'exclude_returns', 'exclude_returned',
        'exclude_has_return', 'exclude_has_returns', 'exclude_with_return', 'exclude_with_returns'
    ))

def is_exclude_non_return(data) -> bool:
    return _check_filter(data, (
        'exclude_non_return', 'exclude_non_returns', 'exclude_no_return',
        'exclude_no_returns', 'exclude_without_return', 'exclude_without_returns'
    ))


def build_purchase_mongo_query(base_query: dict, data) -> dict:
    and_clauses = []
    if base_query:
        and_clauses.append(base_query)

    req_status = getattr(data, 'status', None)
    if req_status and req_status not in ["ALL", "all", ""]:
        st_upper = str(req_status).upper()
        if st_upper in ["CANCELED", "CANCELLED"]:
            and_clauses.append({"status": {"$in": ["CANCELED", "canceled", "CANCELLED", "cancelled"]}})
        elif st_upper == "DRAFT":
            and_clauses.append({"status": {"$in": ["DRAFT", "draft", "Draft"]}})
        elif st_upper == "COMPLETED":
            and_clauses.append({"status": {"$in": ["COMPLETED", "completed", "Completed"]}})
        else:
            and_clauses.append({"status": req_status})

    status_nin = []
    if is_exclude_canceled(data) and (not req_status or str(req_status).upper() not in ["CANCELED", "CANCELLED"]):
        status_nin.extend(["CANCELED", "canceled", "CANCELLED", "cancelled"])
    if is_exclude_draft(data) and (not req_status or str(req_status).upper() != "DRAFT"):
        status_nin.extend(["DRAFT", "draft", "Draft"])
    if status_nin:
        and_clauses.append({"status": {"$nin": list(set(status_nin))}})

    req_pm_status = getattr(data, 'payment_status', None)
    if req_pm_status and str(req_pm_status).strip().upper() not in ["ALL", ""]:
        pm_upper = str(req_pm_status).strip().upper()
        if pm_upper in ["PAID", "COMPLETED"]:
            and_clauses.append({"payment_status": {"$in": ["PAID", "paid", "COMPLETED", "completed", "Paid", "Completed"]}})
        elif pm_upper in ["PARTIAL", "PARTIALLY", "PARTIAL_PAID", "PARTIALLY_PAID"]:
            and_clauses.append({"payment_status": {"$in": [
                "PARTIAL", "partial", "Partial",
                "PARTIALLY_PAID", "partially_paid", "Partially_Paid",
                "PARTIAL_PAID", "partial_paid",
                "PARTIALLY-PAID", "partially-paid",
                "PARTIALY-PAID"
            ]}})
        elif pm_upper in ["PENDING", "UNPAID", "NOT-PAID", "NOT_PAID"]:
            and_clauses.append({"payment_status": {"$in": [
                "PENDING", "pending", "Pending",
                "NOT-PAID", "not-paid", "Not-Paid",
                "NOT_PAID", "not_paid",
                "UNPAID", "unpaid", "Unpaid"
            ]}})
        else:
            and_clauses.append({"payment_status": req_pm_status})

    req_pm_method = getattr(data, 'payment_method', None)
    if req_pm_method and str(req_pm_method).strip().upper() not in ["ALL", ""]:
        pm_clean = str(req_pm_method).strip().upper()
        if pm_clean in ["CREDIT", "ON_CREDIT", "ON CREDIT"]:
            credit_regex = re.compile(r"credit", re.IGNORECASE)
            and_clauses.append({
                "$or": [
                    {"outstanding_amount": {"$gt": 0}},
                    {"payment_status": {"$in": ["PENDING", "pending", "UNPAID", "unpaid", "NOT-PAID", "not-paid", "NOT_PAID", "not_paid", "PARTIAL", "partial", "PARTIAL_PAID", "partially_paid"]}},
                    {"payment_infos": {"$elemMatch": {"$or": [
                        {"method": credit_regex},
                        {"payment_method": credit_regex},
                        {"mode": credit_regex}
                    ]}}},
                    {"payment_method": credit_regex}
                ]
            })
        elif pm_clean in ["BANK", "BANK_TRANSFER", "BANK TRANSFER"]:
            bank_regex = re.compile(r"bank", re.IGNORECASE)
            and_clauses.append({
                "$or": [
                    {"payment_infos": {"$elemMatch": {"$or": [
                        {"method": bank_regex},
                        {"payment_method": bank_regex},
                        {"mode": bank_regex}
                    ]}}},
                    {"payment_info.method": bank_regex},
                    {"payment_method": bank_regex}
                ]
            })
        else:
            method_regex = re.compile(f"^{re.escape(pm_clean)}$", re.IGNORECASE)
            and_clauses.append({
                "$or": [
                    {"payment_infos": {"$elemMatch": {"$or": [
                        {"method": method_regex},
                        {"payment_method": method_regex},
                        {"mode": method_regex}
                    ]}}},
                    {"payment_info.method": method_regex},
                    {"payment_method": method_regex}
                ]
            })

    pm_nin = []
    if is_exclude_not_paid(data):
        pm_nin.extend(["NOT-PAID", "not-paid", "NOT_PAID", "not_paid", "UNPAID", "unpaid"])
    if is_exclude_paid(data):
        pm_nin.extend(["PAID", "paid", "COMPLETED", "completed", "Completed"])
    if is_exclude_partial_paid(data):
        pm_nin.extend(["PARTIAL", "partial", "PARTIALLY_PAID", "partially_paid", "PARTIAL_PAID", "partial_paid", "PARTIALLY-PAID", "partially-paid", "PARTIALY-PAID"])
    if pm_nin:
        and_clauses.append({"payment_status": {"$nin": list(set(pm_nin))}})

    ex_out = is_exclude_outstanding(data)
    ex_non_out = is_exclude_non_outstanding(data) or (getattr(data, 'outstanding', None) is True)

    if ex_out and ex_non_out:
        and_clauses.append({"_id": {"$exists": False}})  # Contradiction: match none
    elif ex_non_out:
        and_clauses.append({"$or": [
            {"outstanding_amount": {"$gt": 0}},
            {"payment_status": {"$in": ["UNPAID", "unpaid", "NOT-PAID", "not-paid", "NOT_PAID", "not_paid", "PARTIAL", "partial", "PARTIAL_PAID", "partially_paid", "PARTIALY-PAID"]}}
        ]})
        and_clauses.append({"payment_status": {"$nin": ["PAID", "paid", "COMPLETED", "completed", "Completed"]}})
        and_clauses.append({"status": {"$nin": ["CANCELED", "canceled", "CANCELLED", "cancelled"]}})
    elif ex_out:
        and_clauses.append({"$or": [
            {"outstanding_amount": {"$lte": 0}},
            {"payment_status": {"$in": ["PAID", "paid", "COMPLETED", "completed", "Completed"]}}
        ]})

    ex_ret = is_exclude_return(data)
    ex_non_ret = is_exclude_non_return(data)

    if ex_ret and ex_non_ret:
        and_clauses.append({"_id": {"$exists": False}})  # Contradiction: match none
    elif ex_ret:
        and_clauses.append({
            "$or": [
                {"returns": {"$exists": False}},
                {"returns": None},
                {"returns": {"$size": 0}},
                {"returns": []}
            ]
        })
    elif ex_non_ret:
        and_clauses.append({
            "$and": [
                {"returns": {"$exists": True, "$ne": None, "$ne": []}},
                {"returns.0": {"$exists": True}}
            ]
        })

    from_date = getattr(data, 'from_date', None)
    to_date = getattr(data, 'to_date', None)
    if from_date or to_date:
        date_cond = {}
        if from_date:
            date_cond["$gte"] = from_date
        if to_date:
            to_date_str = str(to_date)
            if len(to_date_str) <= 10:
                to_date_str += "T23:59:59"
            date_cond["$lte"] = to_date_str
        if date_cond:
            and_clauses.append({"$or": [{"purchase_date": date_cond}, {"created_at": date_cond}]})

    search_q = getattr(data, 'query', None) or getattr(data, 'q', None)
    if search_q:
        regex = {"$regex": str(search_q).strip(), "$options": "i"}
        and_clauses.append({
            "$or": [
                {"invoice_no": regex},
                {"ui_id": regex},
                {"id": regex},
                {"purchase_id": regex},
                {"supplier_id": regex},
                {"supplier.name": regex},
                {"supplier.supplier_name": regex},
                {"items.name": regex}
            ]
        })

    if not and_clauses:
        return {}
    if len(and_clauses) == 1:
        return and_clauses[0]
    return {"$and": and_clauses}


class PurchaseReadDbRepo:
    @staticmethod
    async def create_purchase(purchase: PurchaseReadModel):
        result = await PURCHAESE_COLLECTION.insert_one(purchase.model_dump(mode="json"))
        if result.acknowledged and purchase.shop_id:
            import asyncio
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(purchase.shop_id))
            if purchase.supplier and getattr(purchase.supplier, "supplier_id", None):
                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(purchase.shop_id, purchase.supplier.supplier_id))
        ic(result)
        return result
    
    @staticmethod
    async def add_updatereaddb(purchase: PurchaseReadModel):
        existing_doc = await PURCHAESE_COLLECTION.find_one({"purchase_id": purchase.purchase_id, "shop_id": purchase.shop_id})
        update_data = purchase.model_dump(mode="json")
        if existing_doc:
            if not update_data.get("history") and existing_doc.get("history"):
                update_data["history"] = existing_doc["history"]
            if not update_data.get("version") and existing_doc.get("version"):
                update_data["version"] = existing_doc["version"]

        result = await PURCHAESE_COLLECTION.update_one(
            {"purchase_id": purchase.purchase_id, "shop_id": purchase.shop_id},
            {"$set": update_data},
            upsert=True
        )
        if result.acknowledged and purchase.shop_id:
            import asyncio
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(purchase.shop_id))
            if purchase.supplier and getattr(purchase.supplier, "supplier_id", None):
                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(purchase.shop_id, purchase.supplier.supplier_id))
        ic(result)
        return result

    @staticmethod
    def _populate_limit_fields(doc: dict) -> dict:
        if not doc or not isinstance(doc, dict):
            return doc
        import core.constants as const
        if "update_count" not in doc:
            ver = doc.get("version", "v1") or "v1"
            cnt = 0
            if ver != "v1" and str(ver).startswith("v"):
                try:
                    cnt = max(0, int(str(ver)[1:]) - 1)
                except Exception:
                    cnt = 0
            doc["update_count"] = cnt
        doc["max_updates"] = const.PURCHASE_UPDATE_LIMIT
        doc["can_update"] = doc.get("update_count", 0) < const.PURCHASE_UPDATE_LIMIT
        if str(doc.get("status", "")).upper() in ("CANCELED", "CANCELLED"):
            doc["payment_status"] = "CANCELED"
            doc["can_update"] = False
        return doc

    @staticmethod
    async def update_purchase_with_history(purchase_data: dict, new_version: str):
        try:
            import core.constants as const
            p_id = purchase_data.get("purchase_id") or purchase_data.get("id")
            existing_doc = await PURCHAESE_COLLECTION.find_one({"$or": [{"purchase_id": p_id}, {"id": p_id}], "shop_id": purchase_data["shop_id"]})
            history = []
            if existing_doc:
                history = existing_doc.get("history") or []
            
            import datetime
            update_count = purchase_data.get("update_count")
            if update_count is None:
                update_count = len(history) + 1
            max_updates = const.PURCHASE_UPDATE_LIMIT
            can_update = update_count < const.PURCHASE_UPDATE_LIMIT

            history_entry = {
                "version": new_version,
                "update_count": update_count,
                "date": str(datetime.datetime.utcnow()),
                "payload": {k: v for k, v in purchase_data.items() if k != "history"}
            }
            history.append(history_entry)
            
            purchase_data["version"] = new_version
            purchase_data["update_count"] = update_count
            purchase_data["max_updates"] = max_updates
            purchase_data["can_update"] = can_update
            purchase_data["history"] = history
            
            p_id = purchase_data.get("purchase_id") or purchase_data.get("id")
            await PURCHAESE_COLLECTION.update_one(
                {"$or": [{"purchase_id": p_id}, {"id": p_id}], "shop_id": purchase_data["shop_id"]},
                {"$set": purchase_data},
                upsert=True
            )
            import asyncio
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(purchase_data["shop_id"]))
            if purchase_data.get("supplier") and purchase_data["supplier"].get("supplier_id"):
                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(purchase_data["shop_id"], purchase_data["supplier"]["supplier_id"]))
            if existing_doc and existing_doc.get("supplier") and existing_doc["supplier"].get("supplier_id"):
                old_sup_id = existing_doc["supplier"]["supplier_id"]
                if old_sup_id != (purchase_data.get("supplier") or {}).get("supplier_id"):
                    asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(purchase_data["shop_id"], old_sup_id))
        except Exception as e:
            ic(f"Error in update_purchase_with_history: {e}")
    

    @staticmethod
    async def get_all(
        data:GetAllPurchaseSchemas
    ):
        query = build_purchase_mongo_query({}, data)

        offset = data.offset - 1 if data.offset > 0 else 0
        include_meta = bool(getattr(data, "include_meta", False))
        cursor = PURCHAESE_COLLECTION.find(
            query,
            {"_id": 0}
        ).sort([("created_at", -1), ("purchase_date", -1), ("id", 1), ("_id", 1)]).skip(offset * data.limit).limit(data.limit)
        res = await cursor.to_list(length=None)
        items = [PurchaseReadDbRepo._populate_limit_fields(doc) for doc in res]
        if include_meta:
            total_count = int(await PURCHAESE_COLLECTION.count_documents(query))
            return {"purchases": items, "total_count": total_count}
        return items

    @staticmethod
    async def get_by_shop_id(
        data:GetPurchaseByShopIdSchema
    ):
        base = {"shop_id": data.shop_id}
        if getattr(data, 'supplier_id', None):
            supp_val = str(data.supplier_id).strip()
            base["$or"] = [
                {"supplier.supplier_id": supp_val},
                {"supplier.id": supp_val},
                {"supplier_id": supp_val},
                {"supplier.supplier_name": supp_val},
                {"supplier.name": supp_val}
            ]
        query = build_purchase_mongo_query(base, data)

        offset = data.offset - 1 if data.offset > 0 else 0
        include_meta = bool(getattr(data, "include_meta", False))
        cursor = PURCHAESE_COLLECTION.find(
            query,
            {"_id": 0}
        ).sort([("created_at", -1), ("purchase_date", -1), ("id", 1), ("_id", 1)]).skip(offset * data.limit).limit(data.limit)
        res = await cursor.to_list(length=None)
        items = [PurchaseReadDbRepo._populate_limit_fields(doc) for doc in res]
        if include_meta:
            total_count = int(await PURCHAESE_COLLECTION.count_documents(query))
            return {"purchases": items, "total_count": total_count}
        return items

    @staticmethod
    async def get_by_id(
        data:GetPurchaseByIdSchema
    ) -> Optional[dict]:
        query = {
            "shop_id": data.shop_id,
            "$or": [
                {"purchase_id": data.id},
                {"id": data.id},
                {"ui_id": data.id},
                {"invoice_no": data.id}
            ]
        }

        doc = await PURCHAESE_COLLECTION.find_one(
            query,
            {"_id": 0}
        )
        return PurchaseReadDbRepo._populate_limit_fields(doc) if doc else None

    @staticmethod
    async def get_by_product_id(
        data: GetPurchaseByProductIdSchema
    ) -> List[dict]:
        base = {
            "shop_id": data.shop_id,
            "items.product_id": data.product_id
        }
        query = build_purchase_mongo_query(base, data)
        offset = data.offset - 1 if data.offset > 0 else 0
        cursor = PURCHAESE_COLLECTION.find(
            query,
            {"_id": 0}
        ).sort([("created_at", -1), ("purchase_date", -1), ("id", 1), ("_id", 1)]).skip(offset * data.limit).limit(data.limit)
        res = await cursor.to_list(length=None)
        return [PurchaseReadDbRepo._populate_limit_fields(doc) for doc in res]

    @staticmethod
    async def get_by_supplier_id(
        data: GetPurchaseBySupplierIdSchema
    ) -> List[dict]:
        base = {
            "shop_id": data.shop_id,
            "$or": [
                {"supplier.supplier_id": data.supplier_id},
                {"supplier_id": data.supplier_id}
            ]
        }
        query = build_purchase_mongo_query(base, data)
        offset = data.offset - 1 if data.offset > 0 else 0
        cursor = PURCHAESE_COLLECTION.find(
            query,
            {"_id": 0}
        ).sort([("created_at", -1), ("purchase_date", -1), ("id", 1), ("_id", 1)]).skip(offset * data.limit).limit(data.limit)
        res = await cursor.to_list(length=None)
        return [PurchaseReadDbRepo._populate_limit_fields(doc) for doc in res]
    
    # @staticmethod
    # async def get_all_purchases(data:GetPurchaseByShopIdSchema):
    #     query = {"shop_id": data.shop_id}
    #     if data.query:
    #         query["$or"] = [
    #             {"po_number": {"$regex": data.query, "$options": "i"}},
    #             {"supplier.supplier_name": {"$regex": data.query, "$options": "i"}},
    #             {"purchase_id": {"$regex": data.query, "$options": "i"}}
    #         ]
            
    #     if getattr(data, 'type', None):
    #         query["type"] = data.type
            
    #     if getattr(data, 'supplier_id', None):
    #         query["supplier.supplier_id"] = data.supplier_id
            
    #     if getattr(data, 'from_date', None) or getattr(data, 'to_date', None):
    #         created_at_query = {}
    #         if getattr(data, 'from_date', None):
    #             created_at_query["$gte"] = data.from_date
    #         if getattr(data, 'to_date', None):
    #             to_date_str = data.to_date
    #             if len(to_date_str) <= 10:
    #                 to_date_str += "T23:59:59"
    #             created_at_query["$lte"] = to_date_str
    #         if created_at_query:
    #             query["created_at"] = created_at_query
        
    #     cursor = data.offset-1 if data.offset and data.offset > 0 else 0
    #     purchases_cursor = PURCHAESE_COLLECTION.find(query).limit(data.limit).skip(cursor * data.limit).sort("created_at", -1)
    #     ic(purchases_cursor)
    #     docs = await purchases_cursor.to_list(length=data.limit)
    #     for doc in docs:
    #         if "_id" in doc:
    #             doc["_id"] = str(doc["_id"])
    #     return docs
    
    @staticmethod
    async def update_purchase(purchase_id: str, update_data: PurchaseReadModel):
        data_toupdate=update_data.model_dump(mode="json",exclude_unset=True,exclude_none=True,exclude=["purchase_id","shop_id"])
        
        # Get shop_id before update if not explicitly present in update_data
        shop_id = update_data.shop_id
        if not shop_id:
            existing = await PURCHAESE_COLLECTION.find_one({"purchase_id": purchase_id})
            if existing:
                shop_id = existing.get("shop_id")

        result = await PURCHAESE_COLLECTION.update_one({"purchase_id": purchase_id}, {"$set": data_toupdate})
        
        if result.modified_count > 0 and shop_id:
            import asyncio
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))
            
            supplier_id = getattr(update_data.supplier, "supplier_id", None) if update_data.supplier else None
            if not supplier_id and existing and existing.get("supplier"):
                supplier_id = existing["supplier"].get("supplier_id")
                
            if supplier_id:
                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id))
            
        ic(result)
        return result.modified_count > 0
    
    @staticmethod
    async def delete_purchase(purchase_id: str):
        query = {"$or": [{"purchase_id": purchase_id}, {"id": purchase_id}, {"ui_id": purchase_id}]}
        existing = await PURCHAESE_COLLECTION.find_one(query)
        shop_id = existing.get("shop_id") if existing else None
        
        result = await PURCHAESE_COLLECTION.delete_many(query)
        
        if result.deleted_count > 0 and shop_id:
            import asyncio
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))
            
            supplier_id = existing.get("supplier", {}).get("supplier_id") if existing and isinstance(existing.get("supplier"), dict) else (existing.get("supplier_id") if existing else None)
            if supplier_id:
                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id))
            
        ic(result)
        return result.deleted_count > 0

    @staticmethod
    async def delete_purchase_for_shop(purchase_ids: List[str], shop_id: str) -> tuple[bool, List[str]]:
        """Delete matching purchase docs scoped to shop_id and return (deleted, affected_supplier_ids)."""
        candidates = list({str(pid).strip() for pid in (purchase_ids or []) if pid and str(pid).strip()})
        if not candidates:
            return False, []
        query = {
            "shop_id": shop_id,
            "$or": [
                {"purchase_id": {"$in": candidates}},
                {"id": {"$in": candidates}},
                {"ui_id": {"$in": candidates}},
            ],
        }
        docs = await PURCHAESE_COLLECTION.find(query, {"supplier": 1, "supplier_id": 1}).to_list(length=None)
        supplier_ids: List[str] = []
        for doc in docs:
            sup_obj = doc.get("supplier")
            sup_id = sup_obj.get("supplier_id") if isinstance(sup_obj, dict) else doc.get("supplier_id")
            if sup_id:
                supplier_ids.append(str(sup_id))

        result = await PURCHAESE_COLLECTION.delete_many(query)
        return result.deleted_count > 0, supplier_ids

    # @staticmethod
    # async def get_purchase_by_id(data: GetPurchaseByIdSchema) -> PurchaseReadModel:
    #     purchase_data = await PURCHAESE_COLLECTION.find_one({"purchase_id": data.id,"shop_id": data.shop_id})
    #     if purchase_data:
    #         return PurchaseReadModel(**purchase_data)
    #     return None
    
    # @staticmethod
    # async def get_purchases_by_supplier_id(data: GetPurchaseBySupplierIdSchema):
    #     purchases_cursor = PURCHAESE_COLLECTION.find({"shop_id": data.shop_id,"supplier.supplier_id": data.supplier_id})
    #     docs = await purchases_cursor.to_list(length=100)
    #     for doc in docs:
    #         if "_id" in doc:
    #             doc["_id"] = str(doc["_id"])
    #     return docs
    
    # @staticmethod
    # async def get_purchases_by_inventory_id(data: GetPurchaseByInventoryIdSchema):
    #     purchases_cursor = PURCHAESE_COLLECTION.find({"shop_id": data.shop_id,"products.inventory_id": data.inventory_id})
    #     docs = await purchases_cursor.to_list(length=100)
    #     for doc in docs:
    #         if "_id" in doc:
    #             doc["_id"] = str(doc["_id"])
    #     return docs
        
    @staticmethod
    async def find_existing_invoice(shop_id: str, invoice_no: str, supplier_id: Optional[str] = None) -> Optional[dict]:
        if not invoice_no:
            return None
        query = {
            "shop_id": shop_id,
            "invoice_no": invoice_no,
            "status": {"$nin": ["CANCELED", "canceled", "CANCELLED", "cancelled"]}
        }
        if supplier_id:
            query["supplier.supplier_id"] = supplier_id
        return await PURCHAESE_COLLECTION.find_one(query)

    @staticmethod
    async def check_invoice_uniqueness(shop_id: str, invoice_no: str, exclude_purchase_id: str = None) -> bool:
        if not invoice_no:
            return True
        query = {
            "shop_id": shop_id,
            "invoice_no": invoice_no,
            "status": {"$nin": ["CANCELED", "canceled", "CANCELLED", "cancelled"]}
        }
        if exclude_purchase_id:
            query["purchase_id"] = {"$ne": exclude_purchase_id}
            query["id"] = {"$ne": exclude_purchase_id}
        existing = await PURCHAESE_COLLECTION.find_one(query)
        return existing is None
        
    @staticmethod
    async def get_supplier_stats(shop_id: str, supplier_id: str):
        stats = await SUPPLIER_STATS_COLLECTION.find_one({"shop_id": shop_id, "supplier_id": supplier_id})
        if not stats:
            stats = await SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id)
        
        if stats:
            stats.pop("_id", None)
            return stats
            
        return {
            "purchase_count": 0,
            "total_purchase_value": 0.0,
            "outstanding_count": 0,
            "outstanding_value": 0.0,
            "total_items_bought": 0,
            "last_order_date": None
        }


class PurchaseStatsReadDbRepo:
    @staticmethod
    async def update_stats(shop_id: str):
        try:
            pipeline = [
                {"$match": {"shop_id": shop_id, "status": {"$nin": ["DRAFT", "CANCELED", "canceled", "CANCELLED", "cancelled"]}}},
                {
                    "$group": {
                        "_id": None,
                        "total_purchase_count": {"$sum": 1},
                        "total_purchase_value": {"$sum": "$total_cost"},
                        "pending_count": {
                            "$sum": {"$cond": [{"$gt": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, 1, 0]}
                        },
                        "pending_value": {
                            "$sum": {"$cond": [{"$gt": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, {"$subtract": ["$total_cost", "$paid_amount"]}, 0]}
                        },
                        "completed_count": {
                            "$sum": {"$cond": [{"$lte": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, 1, 0]}
                        },
                        "completed_value": {
                            "$sum": {"$cond": [{"$lte": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, "$total_cost", 0]}
                        }
                    }
                }
            ]
            
            cursor = PURCHAESE_COLLECTION.aggregate(pipeline)
            result = await cursor.to_list(length=1)
            
            stats_data = {
                "shop_id": shop_id,
                "total_purchase_count": 0,
                "total_purchase_value": 0.0,
                "pending_count": 0,
                "pending_value": 0.0,
                "completed_count": 0,
                "completed_value": 0.0,
            }
            
            if result and len(result) > 0:
                agg = result[0]
                stats_data["total_purchase_count"] = agg.get("total_purchase_count", 0)
                stats_data["total_purchase_value"] = agg.get("total_purchase_value", 0.0)
                stats_data["pending_count"] = agg.get("pending_count", 0)
                stats_data["pending_value"] = agg.get("pending_value", 0.0)
                stats_data["completed_count"] = agg.get("completed_count", 0)
                stats_data["completed_value"] = agg.get("completed_value", 0.0)
                
            res = await PURCHASE_STATS_COLLECTION.replace_one(
                {"shop_id": shop_id},
                stats_data,
                upsert=True
            )
            return res
        except Exception as e:
            ic(f"Error updating purchase stats: {e}")
            return None

    @staticmethod
    async def get_stats(shop_id: str):
        stats = await PURCHASE_STATS_COLLECTION.find_one({"shop_id": shop_id})
        return stats


class SupplierStatsReadDbRepo:
    @staticmethod
    async def update_supplier_stats(shop_id: str, supplier_id: str):
        try:
            pipeline = [
                {"$match": {"shop_id": shop_id, "supplier.supplier_id": supplier_id, "status": {"$nin": ["DRAFT", "CANCELED", "canceled", "CANCELLED", "cancelled"]}}},
                {
                    "$group": {
                        "_id": None,
                        "purchase_count": {"$sum": 1},
                        "total_purchase_value": {"$sum": "$total_cost"},
                        "outstanding_count": {
                            "$sum": {"$cond": [{"$gt": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, 1, 0]}
                        },
                        "outstanding_value": {
                            "$sum": {"$cond": [{"$gt": [{"$subtract": ["$total_cost", "$paid_amount"]}, 0]}, {"$subtract": ["$total_cost", "$paid_amount"]}, 0]}
                        },
                        "total_items_bought": {"$sum": "$total_quantity"},
                        "last_order_date": {"$max": "$purchase_date"}
                    }
                }
            ]
            
            cursor = PURCHAESE_COLLECTION.aggregate(pipeline)
            result = await cursor.to_list(length=1)
            
            stats_data = {
                "shop_id": shop_id,
                "supplier_id": supplier_id,
                "purchase_count": 0,
                "total_purchase_value": 0.0,
                "outstanding_count": 0,
                "outstanding_value": 0.0,
                "total_items_bought": 0,
                "last_order_date": None
            }
            
            if result and len(result) > 0:
                agg = result[0]
                stats_data["purchase_count"] = agg.get("purchase_count", 0)
                stats_data["total_purchase_value"] = agg.get("total_purchase_value", 0.0)
                stats_data["outstanding_count"] = agg.get("outstanding_count", 0)
                stats_data["outstanding_value"] = agg.get("outstanding_value", 0.0)
                stats_data["total_items_bought"] = agg.get("total_items_bought", 0)
                stats_data["last_order_date"] = agg.get("last_order_date", None)
                
            res = await SUPPLIER_STATS_COLLECTION.replace_one(
                {"shop_id": shop_id, "supplier_id": supplier_id},
                stats_data,
                upsert=True
            )
            return stats_data
        except Exception as e:
            ic(f"Error updating supplier stats: {e}")
            return None
