from core.utils.user_context import current_user_ctx
from core.utils.user_context import get_activity_log_user_info
from models.service_models.base_service_model import BaseServiceModel
from ..repos.purchase_repo import PurchaseRepo

from core.data_formats.enums.stock_adj_enums import StockAdjustmentMovementType,StockAdjustmentTypesEnum
from typing import Optional,List
from ..models.purchase_model import Purchase,PurchaseItems,PurchaseItemsPricing,PurchaseItemsStoragelocation,PurchaseItemsReorderPoint
from sqlalchemy.ext.asyncio import AsyncSession
from hyperlocal_platform.core.enums.timezone_enum import TimeZoneEnum
from hyperlocal_platform.core.utils.uuid_generator import generate_uuid
from schemas.v1.purchase_schemas.db_schemas import CreatePurchaseDbSchema,CreatePurchaseItemsDbSchema,CreatePurchasePricingDbSchema,CreateStorageLocationDbSchema,UpdatePurchaseDbSchema,UpdatePurchaseItemsDbSchema,UpdatePurchasePricingDbSchema,UpdateStorageLocationDbSchema,DeletePurchaseDbSchema,UpdateReorderPointDbSchema
from schemas.v1.purchase_schemas.request_schema import RecordPurchasePaymentSchema, CreatePurchaseItemsSchema,CreatePurchasePricingSchema,CreatePurchaseSchema,CreateStorageLocationSchema,UpdatePurchaseItemsSchema,UpdatePurchasePricingSchema,UpdatePurchaseSchema,UpdateStorageLocationSchema,DeletePurchaseSchema,PurchaseItemInfos,GetPurchaseByIdSchema,GetAllPurchaseSchemas,GetPurchaseByShopIdSchema,CancelPurchaseSchema
import core.constants as const
from core.errors.messaging_errors import BussinessError,FatalError,RetryableError
from hyperlocal_platform.core.decorators.db_session_handler_dec import start_db_transaction
from core.data_formats.enums.purchase_enums import PurchaseTypeEnums,PurchaseViewsEnums
from icecream import ic
from typing import Union,List,Dict
from datetime import date
from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo
from infras.read_db.models.purchase_model import PurchaseReadModel, SupplierInfo, PurchaseItemReadModel, ReadVariantInfos, ReadBatchInfos, ReadStocksInfos, ReadReorderPointInfos, ReadStorageLocationInfos
import httpx
import json
from messaging.saga_producer import SagaProducer,CreateSagaStateSchema,SagaStatusEnum
from hyperlocal_platform.core.enums.saga_state_enum import SagaStepsValueEnum
from hyperlocal_platform.core.typed_dicts.saga_status_typ_dict import SagaStateExecutionTypDict
from infras.primary_db.services.customfield_service import CustomFieldsService
from schemas.v1.request_schemas.customfield_schema import CreateCustomFieldSchema,CreateCustomFieldValueSchema,BulkCreateCustomFieldValuesSchema,UpdateCustomFieldSchema,UpdateCustomFieldValueSchema,GetFieldByShopIdSchema,GetFieldById,GetFieldByName,GetValueByIdName,GetvaluesByCustomerId

from integrations.utility_service import get_ui_id

def normalize_serial_numbers(serials):
    if not serials:
        return []
    import uuid, json
    result = []
    for item in serials:
        if isinstance(item, str):
            try:
                parsed = json.loads(item)
                if isinstance(parsed, dict):
                    name_val = parsed.get("name") or parsed.get("serialno_name") or parsed.get("serial_no_name") or parsed.get("serial_no") or parsed.get("serialno") or ""
                    id_val = parsed.get("id") or parsed.get("serialno_id") or parsed.get("serial_no_id") or str(uuid.uuid4())
                    result.append({"id": str(id_val), "name": str(name_val)})
                    continue
            except Exception:
                pass
            result.append({"id": str(uuid.uuid4()), "name": item})
        elif isinstance(item, dict):
            name_val = item.get("name") or item.get("serialno_name") or item.get("serial_no_name") or item.get("serial_no") or item.get("serialno") or ""
            id_val = item.get("id") or item.get("serialno_id") or item.get("serial_no_id") or str(uuid.uuid4())
            result.append({"id": str(id_val), "name": str(name_val)})
        elif hasattr(item, "name"):
            name_val = getattr(item, "name", "") or getattr(item, "serialno_name", "") or ""
            id_val = getattr(item, "id", None) or getattr(item, "serialno_id", None) or str(uuid.uuid4())
            result.append({"id": str(id_val), "name": str(name_val)})
        else:
            result.append({"id": str(uuid.uuid4()), "name": str(item)})
    return result

def resolve_serials_from_inventory(itm_serials, db_serialno_infos=None):
    if not itm_serials:
        return []
    
    db_sn_map = {}
    if db_serialno_infos:
        for sn in db_serialno_infos:
            if isinstance(sn, dict):
                s_name = sn.get("name") or sn.get("serialno_name") or sn.get("serial_no_name") or sn.get("serial_no") or sn.get("serialno") or ""
                s_id = sn.get("id") or sn.get("serialno_id") or sn.get("serial_no_id")
                if s_name and s_id:
                    db_sn_map[str(s_name).strip()] = str(s_id)

    result = []
    normalized = normalize_serial_numbers(itm_serials)
    for sn_obj in normalized:
        sn_name = str(sn_obj.get("name", "")).strip()
        if sn_name in db_sn_map:
            sn_obj["id"] = db_sn_map[sn_name]
        result.append(sn_obj)
    return result

def extract_sn_info(sn):
    if not sn:
        return "", None
    if isinstance(sn, dict):
        sn_name = sn.get("name") or sn.get("serialno_name") or sn.get("serial_no_name") or sn.get("serial_no") or sn.get("serialno") or ""
        sn_id = sn.get("id") or sn.get("serialno_id") or sn.get("serial_no_id")
        return sn_name, sn_id
    elif isinstance(sn, str):
        import json
        try:
            parsed = json.loads(sn)
            if isinstance(parsed, dict):
                sn_name = parsed.get("name") or parsed.get("serialno_name") or parsed.get("serial_no_name") or parsed.get("serial_no") or parsed.get("serialno") or ""
                sn_id = parsed.get("id") or parsed.get("serialno_id") or parsed.get("serial_no_id")
                return sn_name, sn_id
            elif isinstance(parsed, str):
                return parsed, None
        except Exception:
            pass
        return sn, None
    elif hasattr(sn, "name"):
        return getattr(sn, "name", ""), getattr(sn, "id", None) or getattr(sn, "serialno_id", None)
    return str(sn), None

def is_same_batch(b1, b2) -> bool:
    if not b1 and not b2:
        return True
    if not b1 or not b2:
        return False

    b1_id = b1.get("id") if isinstance(b1, dict) else getattr(b1, "id", None)
    b2_id = b2.get("id") if isinstance(b2, dict) else getattr(b2, "id", None)

    b1_name = b1.get("name") if isinstance(b1, dict) else getattr(b1, "name", None)
    b2_name = b2.get("name") if isinstance(b2, dict) else getattr(b2, "name", None)

    s_b1_id = str(b1_id).strip() if b1_id and str(b1_id).strip() else None
    s_b2_id = str(b2_id).strip() if b2_id and str(b2_id).strip() else None

    s_b1_name = str(b1_name).strip().lower() if b1_name and str(b1_name).strip() else None
    s_b2_name = str(b2_name).strip().lower() if b2_name and str(b2_name).strip() else None

    if s_b1_id and s_b2_id:
        return s_b1_id == s_b2_id

    if s_b1_name and s_b2_name:
        return s_b1_name == s_b2_name

    if s_b1_id and s_b2_name and s_b1_id.lower() == s_b2_name:
        return True
    if s_b2_id and s_b1_name and s_b2_id.lower() == s_b1_name:
        return True

    if not s_b1_id and not s_b2_id and not s_b1_name and not s_b2_name:
        return True

    return False

async def _send_activity_log(shop_id: str, action: str, entity_id: str, description: str, changes: list = None, entity_name: str = ""):
    try:
        from messaging.main import RabbitMQMessagingConfig
        rabbitmq_msg_obj = RabbitMQMessagingConfig()
        await rabbitmq_msg_obj.publish_event(
            routing_key="activity_logs.routing.key",
            exchange_name="activity_logs.exchange",
            payload={
                "shop_id": shop_id,
                **get_activity_log_user_info(),
                "service": "PURCHASE",
                "action": action,
                "entity_type": "PURCHASE",
                "entity_id": str(entity_id),
                "entity_name": str(entity_name),
                "description": description,
                "changes": changes or []
            },
            headers={}
        )
    except Exception as e:
        ic(f"Failed to log activity: {e}")


async def get_supplier_name(shop_id: str, supplier_id: str) -> str:
    if not supplier_id:
        return "Supplier"
    try:
        from infras.read_db.main import MONGO_CLIENT
        supp_coll = MONGO_CLIENT["SupplierServiceReadDb"]["SupplierCollections"]
        doc = await supp_coll.find_one({"id": supplier_id, "shop_id": shop_id})
        if not doc:
            doc = await supp_coll.find_one({"_id": supplier_id})
        if not doc:
            doc = await supp_coll.find_one({"id": supplier_id})
        if doc and (doc.get("name") or doc.get("supplier_name")):
            return doc.get("name") or doc.get("supplier_name")
    except Exception as e:
        ic(f"Error querying Mongo for supplier_name: {e}")

    try:
        import os
        supplier_service_url = os.getenv("SUPPLIER_SERVICE_URL", "http://127.0.0.1:8002")
        async with httpx.AsyncClient(timeout=3.0) as client:
            res = await client.get(f"{supplier_service_url}/suppliers/by/{shop_id}/{supplier_id}")
            if res.status_code == 200:
                res_data = res.json()
                if res_data and res_data.get("data"):
                    s_data = res_data["data"]
                    if isinstance(s_data, dict) and (s_data.get("name") or s_data.get("supplier_name")):
                        return s_data.get("name") or s_data.get("supplier_name")
    except Exception as e:
        ic(f"Error calling Supplier Service HTTP for supplier_name: {e}")

    return "Supplier"


async def fetch_ui_id_from_utility(shop_id: str) -> str:
    from integrations.utility_service import get_ui_id
    ui_id_res = await get_ui_id(shop_id=shop_id, entity_name="PURCHASE")
    ic("utility get_ui_id res => ", ui_id_res)
    if isinstance(ui_id_res, str) and ui_id_res:
        return ui_id_res
    if isinstance(ui_id_res, dict):
        if "ui_id" in ui_id_res:
            return str(ui_id_res["ui_id"])
        if "formatted_ui_id" in ui_id_res:
            return str(ui_id_res["formatted_ui_id"])
        if "prefix" in ui_id_res and "current_number" in ui_id_res:
            return f"{ui_id_res['prefix']}-{ui_id_res['current_number']}"
        if "prefix" in ui_id_res and "number" in ui_id_res:
            return f"{ui_id_res['prefix']}-{ui_id_res['number']}"
    return f"PUR-{generate_uuid()[:6].upper()}"


class PurchaseService:
    def __init__(self, session:AsyncSession):
        self.session=session
        self.purchase_repo_obj=PurchaseRepo(session=session)


    async def check_invoice_conflict(self, shop_id: str, invoice_no: str, current_id: Optional[str], supplier_id: Optional[str] = None) -> bool:
        if not invoice_no:
            return False

        from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo

        # Check Primary DB
        pg_item = await self.purchase_repo_obj.find_existing_invoice(shop_id=shop_id, invoice_no=invoice_no, supplier_id=supplier_id)
        if pg_item:
            pg_id = pg_item.id
            if current_id and pg_id == current_id:
                return False
            # Found another purchase/draft with the same invoice for this supplier
            return True

        # Check Read DB
        read_item = await PurchaseReadDbRepo.find_existing_invoice(shop_id=shop_id, invoice_no=invoice_no, supplier_id=supplier_id)
        if read_item:
            read_id = read_item.get("purchase_id") or read_item.get("id")
            if current_id and read_id == current_id:
                return False
            # Found another purchase/draft with the same invoice for this supplier
            return True

        return False

    async def save_draft(self, data: CreatePurchaseSchema) -> dict:
        import datetime
        from infras.primary_db.models.purchase_model import (
            Purchase, PurchaseItems, PurchaseItemsPricing,
            PurchaseItemsStoragelocation, PurchaseItemsReorderPoint
        )
        from infras.read_db.models.purchase_model import (
            PurchaseReadModel, PurchaseItemReadModel, SupplierInfo,
            ReadVariantInfos, ReadBatchInfos, ReadStocksInfos,
            ReadReorderPointInfos, ReadStorageLocationInfos
        )
        from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo
        from integrations.utility_service import get_ui_id
        from schemas.v1.purchase_schemas.db_schemas import DeletePurchaseDbSchema

        shop_id = data.shop_id
        supplier_id = data.supplier_id
        requested_id = data.id

        has_conflict = await self.check_invoice_conflict(
            shop_id=shop_id,
            invoice_no=data.invoice_no,
            current_id=requested_id,
            supplier_id=supplier_id
        )

        if has_conflict:
            ic("Invoice number already exists on another purchase")
            return {
                "success": False,
                "msg": "Invoice number already exists",
                "id": requested_id or "",
                "status": "DRAFT"
            }

        purchase_id = requested_id if requested_id else generate_uuid()

        existing = await self.purchase_repo_obj.get_purchase_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))
        existing_read = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))

        ui_id = None
        if existing:
            ui_id = getattr(existing, 'ui_id', None)
            await self.purchase_repo_obj.delete_purchase(DeletePurchaseDbSchema(id=purchase_id, shop_id=shop_id))
        elif existing_read:
            ui_id = existing_read.get("ui_id")

        if not ui_id:
            ui_id = await fetch_ui_id_from_utility(shop_id=shop_id)

        pur_items_toadd = []
        pur_pricing_toadd = []
        pur_stl_toadd = []
        pur_rop_toadd = []
        read_items = []

        calc_infos = data.calculation_infos
        gst_mode = "EXCLUSIVE"
        if calc_infos and getattr(calc_infos, 'gst_type', None):
            gst_mode = str(calc_infos.gst_type).upper()
        elif getattr(data, 'gst_infos', None) and getattr(data.gst_infos, 'type', None):
            gst_mode = str(data.gst_infos.type).upper()

        total_pur_items = len(data.items)
        total_pur_cost = 0.0
        total_gst_amount = 0.0

        for item in data.items:
            item_id = generate_uuid()
            pricing_id = generate_uuid()
            stl_id = generate_uuid()
            rop_id = generate_uuid()

            qty = item.stock_infos.stocks
            buy_price = item.pricing_infos.buy_price
            sell_price = item.pricing_infos.sell_price
            gst_str = item.gst or "0%"
            gst_val = float(gst_str.replace("%", "").strip()) / 100.0 if "%" in gst_str else 0.0

            if gst_mode == "INCLUSIVE":
                item_total = round(qty * (buy_price * (1.0 + gst_val)), 2)
                item_taxable = round(item_total / (1.0 + gst_val), 2)
                gst_amt = round(item_total - item_taxable, 2)
            else:
                item_taxable = round(qty * buy_price, 2)
                gst_amt = round(item_taxable * gst_val, 2)
                item_total = round(item_taxable + gst_amt, 2)

            total_pur_cost += item_taxable
            total_gst_amount += gst_amt

            batch_id = None
            if item.batch_infos:
                if isinstance(item.batch_infos, dict):
                    batch_id = item.batch_infos.get("id") or item.batch_infos.get("batch_id")
                else:
                    batch_id = getattr(item.batch_infos, "id", None)

            normalized_serials = normalize_serial_numbers(item.serialno_numbers)

            pur_items_toadd.append(PurchaseItems(
                id=item_id,
                purchase_id=purchase_id,
                product_id=item.product_id,
                variant_id=item.variant_id,
                batch_id=batch_id,
                serial_numbers=normalized_serials,
                gst=item.gst,
                stocks=qty,
                stocks_before=0,
                stocks_after=qty
            ))

            pur_pricing_toadd.append(PurchaseItemsPricing(
                purchase_item_id=item_id,
                purchase_id=purchase_id,
                buy_price=buy_price,
                sell_price=sell_price
            ))

            stl_name = item.storage_location_infos.name if item.storage_location_infos else "Default"
            pur_stl_toadd.append(PurchaseItemsStoragelocation(
                purchase_item_id=item_id,
                purchase_id=purchase_id,
                name=stl_name
            ))

            rop_val = item.reorder_point_infos.reorder_point if item.reorder_point_infos else 0.0
            pur_rop_toadd.append(PurchaseItemsReorderPoint(
                purchase_item_id=item_id,
                purchase_id=purchase_id,
                reorder_point=rop_val
            ))

            read_items.append(PurchaseItemReadModel(
                id=item_id,
                product_id=item.product_id,
                ui_id=item_id[:8],
                name="Draft Item",
                variant_infos=ReadVariantInfos(id=item.variant_id, name="Variant") if item.variant_id else None,
                stocks_infos=ReadStocksInfos(stocks=qty, stocks_before=0, stocks_after=qty),
                reorder_point_infos=ReadReorderPointInfos(id=rop_id, reorder_point=rop_val),
                storage_location_infos=ReadStorageLocationInfos(id=stl_id, name=stl_name),
                serial_numbers=normalized_serials,
                sell_price=sell_price,
                buy_price=buy_price,
                total_amount=item_total,
                gst=item.gst
            ))

        item_infos_dict = {
            "total_pur_items": total_pur_items,
            "total_pur_cost": total_pur_cost,
            "total_gst_amount": total_gst_amount
        }

        payment_infos_dict = [p.model_dump(mode="json") for p in data.payment_infos] if data.payment_infos else []
        calc_dict = data.calculation_infos.model_dump(mode="json") if data.calculation_infos else {}
        charges_dict = data.charges_infos.model_dump(mode="json") if data.charges_infos else {}
        gst_dict = data.gst_infos.model_dump(mode="json") if data.gst_infos else {}

        pur_type_val = data.type.value if hasattr(data.type, 'value') else str(data.type)

        purchase_model = Purchase(
            id=purchase_id,
            ui_id=ui_id,
            shop_id=shop_id,
            supplier_id=supplier_id,
            invoice_no=data.invoice_no,
            notes=data.notes,
            type=pur_type_val,
            status="DRAFT",
            purchase_view=True,
            calculation_infos=calc_dict,
            charges_infos=charges_dict,
            item_infos=item_infos_dict,
            payment_infos=payment_infos_dict,
            date=datetime.datetime.combine(data.purchase_date, datetime.time.min),
            gst_infos=gst_dict,
            version="v1",
            update_count=0,
            max_updates=const.PURCHASE_UPDATE_LIMIT
        )

        await self.purchase_repo_obj.create_bulk_purchase([purchase_model])
        if pur_items_toadd:
            await self.purchase_repo_obj.create_bulk_items(pur_items_toadd)
        if pur_pricing_toadd:
            await self.purchase_repo_obj.create_bulk_pricing(pur_pricing_toadd)
        if pur_rop_toadd:
            await self.purchase_repo_obj.create_bulk_rop(pur_rop_toadd)
        if pur_stl_toadd:
            await self.purchase_repo_obj.create_bulk_stl(pur_stl_toadd)

        supplier_name = await get_supplier_name(shop_id, supplier_id)
        supplier_info = SupplierInfo(supplier_id=supplier_id, supplier_name=supplier_name)
        u_ctx = current_user_ctx.get() or {}
        u_email = u_ctx.get("email", "")
        u_name = u_ctx.get("name") or u_ctx.get("user_name")
        if not u_name and u_email:
            u_name = u_email.split("@")[0]
        f_added_by = u_name or "System"
        if u_email and f_added_by != u_email and f"- {u_email}" not in f_added_by:
            f_added_by = f"{f_added_by} - {u_email}"
        elif u_email and not u_name:
            f_added_by = u_email

        transport_ch = float(charges_dict.get("transport_charge", 0) or 0)
        other_ch = float(charges_dict.get("other_charge", 0) or 0)
        distribute_by = str(calc_dict.get("distribute_by", "NONE")).upper()
        draft_total_cost = round(total_pur_cost + total_gst_amount + (transport_ch + other_ch if distribute_by == "NONE" else 0.0), 2)

        purchase_read_model = PurchaseReadModel(
            purchase_id=purchase_id,
            ui_id=ui_id,
            invoice_no=data.invoice_no or ui_id,
            notes=data.notes,
            shop_id=shop_id,
            purchase_date=datetime.datetime.combine(data.purchase_date, datetime.time.min),
            status="DRAFT",
            supplier=supplier_info,
            total_cost=draft_total_cost,
            item_infos=item_infos_dict,
            payment_infos=payment_infos_dict,
            payment_status="DRAFT",
            outstanding_amount=0.0,
            charges_infos=charges_dict,
            calculations=calc_dict,
            gst_infos=gst_dict,
            custom_fields=data.custom_fields or {},
            items=read_items,
            version="v1",
            update_count=0,
            max_updates=const.PURCHASE_UPDATE_LIMIT,
            can_update=True,
            paid_amount=0.0,
            added_by=f_added_by,
            user_id=u_ctx.get("user_id"),
            user_name=u_name,
            user_email=u_email,
            user_role=u_ctx.get("role", ""),
            user_info=u_ctx
        )

        await PurchaseReadDbRepo.add_updatereaddb(purchase_read_model)

        return {
            "success": True,
            "id": purchase_id,
            "ui_id": ui_id,
            "status": "DRAFT",
            "msg": "Draft purchase saved successfully"
        }

    async def create(self, data: CreatePurchaseSchema, executing_user_id: Optional[str] = None):
        if getattr(data, 'status', None) == "DRAFT":
            return await self.save_draft(data)

        # Validate paid amount against total purchase cost
        calc_infos = data.calculation_infos
        gst_mode = "EXCLUSIVE"
        if calc_infos and getattr(calc_infos, 'gst_type', None):
            gst_mode = str(calc_infos.gst_type).upper()
        elif getattr(data, 'gst_infos', None) and getattr(data.gst_infos, 'type', None):
            gst_mode = str(data.gst_infos.type).upper()

        total_item_cost = 0.0
        for item in data.items:
            qty = item.stock_infos.stocks
            buy_price = item.pricing_infos.buy_price
            gst_str = item.gst or "0%"
            gst_val = float(gst_str.replace("%", "").strip()) / 100.0 if "%" in gst_str else 0.0
            if gst_mode == "INCLUSIVE":
                item_cost = round(qty * (buy_price * (1.0 + gst_val)), 2)
            else:
                item_cost = round(qty * (buy_price + (buy_price * gst_val)), 2)
            total_item_cost += item_cost
        
        charges_dict = data.charges_infos.model_dump(mode="json") if data.charges_infos else {}
        transport_ch = float(charges_dict.get("transport_charge", 0) or 0)
        other_ch = float(charges_dict.get("other_charge", 0) or 0)
        distribute_by = str(getattr(calc_infos, "distribute_by", "NONE")).upper() if calc_infos else "NONE"
        total_charges = (transport_ch + other_ch) if distribute_by == "NONE" else 0.0

        total_purchase_cost = round(total_item_cost + total_charges, 2)
        
        total_paid = sum(p.amount for p in data.payment_infos) if data.payment_infos else 0.0
        if round(total_paid, 2) > round(total_purchase_cost, 2):
            ic("Paid amount exceeds total purchase cost, leading to negative outstanding balance.")
            return False

        shop_id = data.shop_id
        requested_id = data.id

        has_conflict = await self.check_invoice_conflict(
            shop_id=shop_id,
            invoice_no=data.invoice_no,
            current_id=requested_id,
            supplier_id=data.supplier_id
        )

        if has_conflict:
            ic("Invoice number already exists on another purchase")
            return False

        effective_id = requested_id if requested_id else generate_uuid()
        ui_id = getattr(data, 'ui_id', None)
        if not ui_id and requested_id:
            existing = await self.purchase_repo_obj.get_purchase_by_id(GetPurchaseByIdSchema(id=requested_id, shop_id=shop_id))
            if existing and getattr(existing, 'ui_id', None):
                ui_id = existing.ui_id
            else:
                from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo
                existing_read = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=requested_id, shop_id=shop_id))
                if existing_read and existing_read.get("ui_id"):
                    ui_id = existing_read.get("ui_id")
        if not ui_id:
            ui_id = await fetch_ui_id_from_utility(shop_id=data.shop_id)

        saga_id: str = generate_uuid()
        steps = {
            "SUPPLIER_VERIFY": SagaStepsValueEnum.PENDING,
            "PRODUCT_VERIFY_UPDATE": SagaStepsValueEnum.PENDING,
            "FETCHING_PRODUCTS": SagaStepsValueEnum.PENDING
        }

        u_ctx = current_user_ctx.get() or {}
        payload_data = data.model_dump(mode="json")
        if effective_id:
            payload_data["id"] = effective_id
            data.id = effective_id
        payload_data["ui_id"] = ui_id
        payload_data["user_infos"] = u_ctx
        payload_data["user_info"] = u_ctx
        payload_data["executing_user_id"] = executing_user_id

        saga_data = {"purchase": payload_data, "executing_user_id": executing_user_id, "user_infos": u_ctx, "user_info": u_ctx}
        await SagaProducer.emit(
            saga_payload=CreateSagaStateSchema(
                id=saga_id,
                status=SagaStatusEnum.IN_PROGRESS,
                type="PURCHASE_CREATED",
                steps=steps,
                execution=SagaStateExecutionTypDict(
                    step="SUPPLIER_VERIFY",
                    service="SUPPLIERS"
                ),
                data=saga_data
            ),
            routing_key="suppliers.service.routing.key",
            exchange_name="suppliers.service.exchange",
            headers={
                "reply_key": "purchase.producer.routing.key",
                "reply_exchange": "purchase.producer.exchange",
                "reply_entity_name": "create_purchase",
                "reply_service_name": "PURCHASE",
                "service_name": "SUPPLIERS",
                "entity_name": "get_supplier_by_id",
                "body": {
                    "shop_id": data.shop_id,
                    "id": data.supplier_id
                }
            }
        )

        return True


        



    def _convert_update_to_create_schema(self, data: UpdatePurchaseSchema, existing_ui_id: Optional[str] = None, status: str = "DRAFT") -> CreatePurchaseSchema:
        from schemas.v1.purchase_schemas.request_schema import (
            CreatePurchaseSchema, CreatePurchaseItemsSchema, PurchaseGstInfos
        )
        from schemas.v1.purchase_schemas.custom_types import (
            PurchaseCalculationInfos, PurchaseChargeInfos, PurchasePricingInfos, PurchaseStocksInfosType
        )
        from core.data_formats.enums.purchase_enums import PurchaseTypeEnums
        from datetime import date

        create_items = []
        for itm in (data.items or []):
            pricing = itm.pricing_infos or PurchasePricingInfos(buy_price=0.0, sell_price=0.0)
            gst_str = itm.gst if itm.gst is not None else "0%"
            stock = itm.stock_infos if itm.stock_infos else PurchaseStocksInfosType(stocks=1.0)
            create_items.append(
                CreatePurchaseItemsSchema(
                    product_id=itm.product_id,
                    variant_id=itm.variant_id,
                    batch_infos=itm.batch_infos,
                    serialno_numbers=itm.serialno_numbers,
                    storage_location_infos=itm.storage_location_infos,
                    reorder_point_infos=itm.reorder_point_infos,
                    pricing_infos=pricing,
                    gst=gst_str,
                    stock_infos=stock
                )
            )

        calc_infos = data.calculation_infos or PurchaseCalculationInfos(distribute_by="NONE", gst_type="EXCLUSIVE")
        gst_mode = "EXCLUSIVE"
        if getattr(calc_infos, 'gst_type', None):
            gst_mode = "EXCLUSIVE" if str(calc_infos.gst_type).upper() == "EXCLUSIVE" else "INCLUSIVE"
        gst_infos = getattr(data, 'gst_infos', None) or PurchaseGstInfos(type=gst_mode)

        charges = data.charges_infos or PurchaseChargeInfos(transport_charge=0.0, other_charge=0.0)
        payments = data.payment_infos or []
        p_date = data.purchase_date if data.purchase_date else date.today()

        return CreatePurchaseSchema(
            id=data.id,
            shop_id=data.shop_id,
            supplier_id=data.supplier_id or "",
            type=getattr(data, 'type', None) or PurchaseTypeEnums.DIRECT,
            status=status,
            calculation_infos=calc_infos,
            gst_infos=gst_infos,
            charges_infos=charges,
            payment_infos=payments,
            purchase_date=p_date,
            items=create_items,
            invoice_no=data.invoice_no,
            notes=data.notes,
            custom_fields=data.custom_fields or {}
        )

    async def update(self, data: UpdatePurchaseSchema, user_id: Optional[str] = None):
        purchase_repo_obj = PurchaseRepo(session=self.session)
        items_toadd = []
        items_toupdate = []
        pricing_toadd = []
        pricing_toupdate = []
        stl_toadd = []
        stl_toupdate = []
        rop_toadd = []
        rop_toupdate = []
        inventory_toupdate = []

        item_infos = {
            'total_pur_items': 0,
            'total_pur_stocks': 0,
            'total_pur_cost': 0,
            'total_gst_amount': 0
        }

        pur_get_res = await purchase_repo_obj.get_purchase_by_id(data=GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
        ic(pur_get_res)
        existing_read_doc_initial = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
        existing_read_doc = existing_read_doc_initial

        if not pur_get_res and not existing_read_doc_initial:
            ic("The give purchase was not found")
            return False

        original_supplier_id = pur_get_res.supplier_id if pur_get_res else (existing_read_doc_initial.get("supplier_id") or existing_read_doc_initial.get("supplier", {}).get("supplier_id"))

        current_status = getattr(pur_get_res, 'status', None) or (existing_read_doc_initial.get("status") if existing_read_doc_initial else None)
        
        # Handle DRAFT purchase update or promotion to COMPLETED
        if current_status and str(current_status).upper() == "DRAFT":
            target_status = str(data.status or "DRAFT").upper()
            existing_ui_id = getattr(pur_get_res, "ui_id", None) or (existing_read_doc_initial.get("ui_id") if existing_read_doc_initial else None)
            if target_status == "DRAFT":
                create_data = self._convert_update_to_create_schema(data, existing_ui_id=existing_ui_id, status="DRAFT")
                res = await self.save_draft(create_data)
                if isinstance(res, dict):
                    return res.get("success", False)
                return bool(res)
            elif target_status == "COMPLETED":
                create_data = self._convert_update_to_create_schema(data, existing_ui_id=existing_ui_id, status="COMPLETED")
                res = await self.create(create_data, executing_user_id=user_id)
                return bool(res)
        if current_status and str(current_status).upper() == "CANCELED":
            from fastapi import HTTPException
            from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Updating Purchase",
                    status_code=400,
                    description="Cannot edit or update a purchase that has been canceled.",
                    success=False
                )
            )

        # Check update limit against constant
        current_update_count = getattr(pur_get_res, 'update_count', 0)
        if current_update_count is None:
            current_update_count = 0
            old_ver = getattr(pur_get_res, 'version', 'v1') or 'v1'
            if old_ver != 'v1' and str(old_ver).startswith('v'):
                try:
                    current_update_count = max(0, int(str(old_ver)[1:]) - 1)
                except Exception:
                    pass
        elif current_update_count == 0:
            if existing_read_doc_initial and existing_read_doc_initial.get("update_count"):
                current_update_count = existing_read_doc_initial.get("update_count", 0)

        if current_update_count >= const.PURCHASE_UPDATE_LIMIT:
            from fastapi import HTTPException
            from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Updating Purchase",
                    status_code=400,
                    description=f"Purchase update limit reached. This purchase has already been updated {current_update_count} time(s) (Maximum allowed: {const.PURCHASE_UPDATE_LIMIT}).",
                    success=False
                )
            )

        new_update_count = current_update_count + 1

        original_outstanding = float(existing_read_doc_initial.get("outstanding_amount", 0.0)) if existing_read_doc_initial else 0.0
        original_supplier_name = existing_read_doc_initial.get("supplier", {}).get("supplier_name") if existing_read_doc_initial else None
        old_payments_list = existing_read_doc_initial.get("payment_infos", []) if existing_read_doc_initial else []
        original_paid_amount = sum(float(p.get("amount", 0.0)) for p in old_payments_list)

        effective_supplier_id = data.supplier_id if data.supplier_id else pur_get_res.supplier_id
        effective_invoice_no = data.invoice_no if data.invoice_no is not None else pur_get_res.invoice_no
        effective_pur_identifier = getattr(pur_get_res, "ui_id", None) or effective_invoice_no or data.id

        if effective_invoice_no:
            has_conflict = await self.check_invoice_conflict(
                shop_id=data.shop_id,
                invoice_no=effective_invoice_no,
                current_id=data.id,
                supplier_id=effective_supplier_id
            )
            if has_conflict:
                from fastapi import HTTPException
                from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                raise HTTPException(
                    status_code=400,
                    detail=ErrorResponseTypDict(
                        msg="Error : Updating Purchase",
                        status_code=400,
                        description="Invoice number already exists for this supplier",
                        success=False
                    )
                )

        # If data.items is not provided, preserve existing items
        if data.items is None:
            from schemas.v1.purchase_schemas.custom_types import (
                PurchasePricingInfos, PurchaseStorageLocationInfos,
                PurchaseReorderPointInfosType, PurchaseBatchInfosType, PurchaseStocksInfosType
            )
            data.items = []
            for db_itm in pur_get_res.items:
                pricing = None
                if db_itm.pricing_infos:
                    pricing = PurchasePricingInfos(
                        buy_price=float(db_itm.pricing_infos[0].buy_price),
                        sell_price=float(db_itm.pricing_infos[0].sell_price)
                    )
                stl = None
                if db_itm.storage_locations:
                    stl = PurchaseStorageLocationInfos(name=db_itm.storage_locations[0].name)
                rop = None
                if db_itm.reorder_point:
                    rop = PurchaseReorderPointInfosType(reorder_point=float(db_itm.reorder_point[0].reorder_point))
                
                batch_inf = PurchaseBatchInfosType(id=db_itm.batch_id) if db_itm.batch_id else None
                
                data.items.append(
                    UpdatePurchaseItemsSchema(
                        id=db_itm.id,
                        product_id=db_itm.product_id,
                        variant_id=db_itm.variant_id,
                        batch_infos=batch_inf,
                        serialno_numbers=db_itm.serial_numbers,
                        storage_location_infos=stl,
                        reorder_point_infos=rop,
                        pricing_infos=pricing,
                        gst=str(db_itm.gst) if db_itm.gst is not None else None,
                        stock_infos=PurchaseStocksInfosType(
                            stocks=float(db_itm.stocks)
                        )
                    )
                )

        # Handle Item Removal / Skipping / Replacement
        incoming_item_ids = {item.id for item in data.items if item.id}
        incoming_product_ids = {item.product_id for item in data.items if item.product_id}

        items_todelete_ids = []
        removed_items = []

        for db_item in pur_get_res.items:
            if db_item.id not in incoming_item_ids and db_item.product_id not in incoming_product_ids:
                removed_items.append(db_item)
                items_todelete_ids.append(db_item.id)

        # Fetch product metadata from Mongo for both incoming and existing DB products
        all_product_ids = list(set([itm.product_id for itm in data.items] + [itm.product_id for itm in pur_get_res.items]))
        from infras.read_db.main import MONGO_CLIENT
        prod_inv_collection = MONGO_CLIENT["InventoryServiceReadDb"]["ProdInvCollections"]
        cursor = prod_inv_collection.find({"id": {"$in": all_product_ids}, "shop_id": data.shop_id})
        product_docs = {doc["id"]: doc async for doc in cursor}

        # Check stock sufficiency and revert stock for removed/skipped items
        for removed_item in removed_items:
            prod_doc = product_docs.get(removed_item.product_id) or {}
            type_infos = prod_doc.get("type_infos") or {}
            has_batch = type_infos.get("has_batch") if type_infos and "has_batch" in type_infos else prod_doc.get("has_batch", False)
            has_variant = type_infos.get("has_variant") if type_infos and "has_variant" in type_infos else prod_doc.get("has_variant", False)
            has_serialno = type_infos.get("has_serialno") if type_infos and "has_serialno" in type_infos else prod_doc.get("has_serialno", False)
            
            target_stock_infos = {}
            if has_variant and removed_item.variant_id:
                variants = prod_doc.get("variants") or {}
                variant_data = {}
                if isinstance(variants, dict):
                    variant_data = variants.get(removed_item.variant_id) or {}
                elif isinstance(variants, list):
                    for v in variants:
                        if v.get("id") == removed_item.variant_id:
                            variant_data = v
                            break
                if has_batch and removed_item.batch_id:
                    batches_list = variant_data.get("batch_infos") or []
                    for b in batches_list:
                        if b.get("id") == removed_item.batch_id or b.get("name") == removed_item.batch_id:
                            target_stock_infos = b.get("stock_infos") or {}
                            break
                else:
                    target_stock_infos = variant_data.get("stock_infos") or {}
            elif has_batch and removed_item.batch_id:
                batches_list = prod_doc.get("batch_infos") or []
                for b in batches_list:
                    if b.get("id") == removed_item.batch_id or b.get("name") == removed_item.batch_id:
                        target_stock_infos = b.get("stock_infos") or {}
                        break
            else:
                target_stock_infos = prod_doc.get("stock_infos") or {}

            physical_stock = float(target_stock_infos.get("physical_stocks") or 0.0)
            purchased_qty = float(removed_item.stocks or 0.0)

            if physical_stock < purchased_qty:
                from fastapi import HTTPException
                from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                raise HTTPException(
                    status_code=400,
                    detail=ErrorResponseTypDict(
                        msg="Error : Updating Purchase",
                        status_code=400,
                        description=f"Cannot remove product '{removed_item.product_id}' because current physical stock ({physical_stock}) is less than purchased stock ({purchased_qty}) to revert.",
                        success=False
                    )
                )

            target_batch_id = removed_item.batch_id
            if not target_batch_id and existing_read_doc:
                for ex_itm in existing_read_doc.get("items", []):
                    if ex_itm.get("id") == removed_item.id or ex_itm.get("product_id") == removed_item.product_id:
                        if ex_itm.get("batch_infos"):
                            target_batch_id = ex_itm["batch_infos"].get("id")
                            break
            if not target_batch_id and has_batch:
                if has_variant and removed_item.variant_id:
                    variants = prod_doc.get("variants") or {}
                    variant_data = {}
                    if isinstance(variants, dict):
                        variant_data = variants.get(removed_item.variant_id) or {}
                    elif isinstance(variants, list):
                        for v in variants:
                            if v.get("id") == removed_item.variant_id:
                                variant_data = v
                                break
                    batches_list = variant_data.get("batch_infos") or []
                else:
                    batches_list = prod_doc.get("batch_infos") or []
                if batches_list:
                    target_batch_id = batches_list[0].get("id")

            removed_sn_infos = []
            if has_variant and removed_item.variant_id:
                variants = prod_doc.get("variants") or {}
                variant_data = {}
                if isinstance(variants, dict):
                    variant_data = variants.get(removed_item.variant_id) or {}
                elif isinstance(variants, list):
                    for v in variants:
                        if v.get("id") == removed_item.variant_id:
                            variant_data = v
                            break
                if has_batch and removed_item.batch_id:
                    batches_list = variant_data.get("batch_infos") or []
                    batch_data = {}
                    for b in batches_list:
                        if b.get("id") == removed_item.batch_id or b.get("name") == removed_item.batch_id:
                            batch_data = b
                            break
                    rem_prod_sns = batch_data.get("serialno_infos") or []
                else:
                    rem_prod_sns = variant_data.get("serialno_infos") or []
            elif has_batch and removed_item.batch_id:
                batches_list = prod_doc.get("batch_infos") or []
                batch_data = {}
                for b in batches_list:
                    if b.get("id") == removed_item.batch_id or b.get("name") == removed_item.batch_id:
                        batch_data = b
                        break
                rem_prod_sns = batch_data.get("serialno_infos") or []
            else:
                rem_prod_sns = prod_doc.get("serialno_infos") or []
            rem_sn_map = {sn.get("name"): sn.get("id") for sn in rem_prod_sns if isinstance(sn, dict) and sn.get("name")}
            for sn in (removed_item.serial_numbers or []):
                sn_name, sn_id = extract_sn_info(sn)
                resolved_id = sn_id or rem_sn_map.get(sn_name)
                if sn_name:
                    if resolved_id:
                        removed_sn_infos.append({"id": resolved_id, "name": sn_name})
                    else:
                        removed_sn_infos.append({"name": sn_name})

            inventory_toupdate.append({
                'shop_id': data.shop_id,
                'product_id': removed_item.product_id,
                'variant_id': removed_item.variant_id,
                'batch_infos': {'id': target_batch_id} if target_batch_id else None,
                'serialno_infos': removed_sn_infos,
                'storage_location': removed_item.storage_locations[0].name if removed_item.storage_locations else None,
                'reorder_point': removed_item.reorder_point[0].reorder_point if removed_item.reorder_point else None,
                'gst': removed_item.gst,
                'buy_price': removed_item.pricing_infos[0].buy_price if removed_item.pricing_infos else 0.0,
                'sell_price': removed_item.pricing_infos[0].sell_price if removed_item.pricing_infos else 0.0,
                'stocks': purchased_qty,
                'type': 'DECREMENT',
                "entity_name": 'PURCHASE_UPDATE',
                "entity_id": effective_pur_identifier,
                'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
            })

        # Prevent duplicate item IDs in update payload
        incoming_item_ids_list = [item.id for item in data.items if item.id]
        if len(incoming_item_ids_list) != len(set(incoming_item_ids_list)):
            from fastapi import HTTPException
            from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Updating Purchase",
                    status_code=400,
                    description="Duplicate purchase item IDs are not allowed",
                    success=False
                )
            )

        # Prevent duplicate product/variant/batch combinations in update payload
        for i, item in enumerate(data.items):
            for prev_item in data.items[:i]:
                if prev_item.product_id == item.product_id and prev_item.variant_id == item.variant_id:
                    if is_same_batch(prev_item.batch_infos, item.batch_infos):
                        from fastapi import HTTPException
                        from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Error : Updating Purchase",
                                status_code=400,
                                description="Duplicate product with same variant or batch id could not be added",
                                success=False
                            )
                        )

        # Verify that all product IDs in payload actually exist in the database
        for item in data.items:
            if item.product_id not in product_docs:
                from fastapi import HTTPException
                from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                raise HTTPException(
                    status_code=400,
                    detail=ErrorResponseTypDict(
                        msg="Error : Updating Purchase",
                        status_code=400,
                        description=f"Product with ID {item.product_id} not found.",
                        success=False
                    )
                )
        
        mapped_items={item.id: item for item in pur_get_res.items}
        ic(mapped_items)

        # Secondary map: (product_id, variant_id, batch_id) -> db_item
        # Used to detect when a payload item without an ID matches an existing DB item
        mapped_items_by_product_combo = {}
        for db_item_x in pur_get_res.items:
            combo_key = (db_item_x.product_id, db_item_x.variant_id, db_item_x.batch_id)
            mapped_items_by_product_combo[combo_key] = db_item_x
        
        # Validate paid amount before performing any database updates
        temp_total_pur_cost = 0.0
        temp_total_gst_amount = 0.0
        
        for item in data.items:
            prod_doc = product_docs.get(item.product_id) or {}
            type_infos = prod_doc.get("type_infos") or {}
            
            t_gst = item.gst
            t_stocks = item.stock_infos.stocks
            
            pur_item_id = item.id
            is_new = not pur_item_id or pur_item_id not in mapped_items

            # Check combo match (product_id + variant_id + batch_id) to detect
            # an item sent without ID that actually exists in this purchase already
            if is_new:
                _v_chk = item.variant_id
                _b_chk = (item.batch_infos.id if item.batch_infos else None)
                _combo_match = mapped_items_by_product_combo.get((item.product_id, _v_chk, _b_chk))
                if _combo_match:
                    pur_item_id = _combo_match.id
                    is_new = False

            if is_new:
                if not item.stock_infos or not item.pricing_infos or item.stock_infos.stocks is None:
                    from fastapi import HTTPException
                    from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                    raise HTTPException(
                        status_code=400,
                        detail=ErrorResponseTypDict(
                            msg="Error : Updating Purchase",
                            status_code=400,
                            description="Pricing infos and stock infos are mandatory for new items",
                            success=False
                        )
                    )
                prev_pricing = None
                prev_gst_infos = pur_get_res.gst_infos
                stock_toupdate = t_stocks
            else:
                db_item = mapped_items[pur_item_id]
                prev_pricing = db_item.pricing_infos[0] if db_item.pricing_infos else None
                prev_gst_infos = pur_get_res.gst_infos
                stock_toupdate = t_stocks

            db_item_local = mapped_items.get(pur_item_id) if not is_new else None
            item_gst = t_gst or (db_item_local.gst if db_item_local else (prod_doc.get("gst") or "0%"))
            buy_price_val = item.pricing_infos.buy_price if item.pricing_infos else (prev_pricing.buy_price if prev_pricing else 0.0)
            
            effective_gst_infos = getattr(data, "gst_infos", None) or prev_gst_infos
            gst_type = ""
            if effective_gst_infos:
                if isinstance(effective_gst_infos, dict):
                    gst_type = effective_gst_infos.get('type') or ""
                else:
                    gst_type = getattr(effective_gst_infos, 'type', '') or ""
            if not gst_type:
                gst_type = "EXCLUSIVE"

            gst_rate = 0.0
            if item_gst and item_gst.endswith('%'):
                try:
                    gst_rate = float(item_gst[:-1]) / 100.0
                except ValueError:
                    gst_rate = 0.0

            if str(gst_type).upper() == "INCLUSIVE":
                line_total = round(stock_toupdate * (buy_price_val * (1.0 + gst_rate)), 2)
                line_taxable = round(line_total / (1.0 + gst_rate), 2)
                line_gst = round(line_total - line_taxable, 2)
            else:
                line_taxable = round(stock_toupdate * buy_price_val, 2)
                line_gst = round(line_taxable * gst_rate, 2)

            temp_total_pur_cost += line_taxable
            temp_total_gst_amount += line_gst

        existing_read_doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
        payment_infos = data.payment_infos if data.payment_infos is not None else (existing_read_doc.get("payment_infos") if existing_read_doc else [])
        payment_infos_dicts = [p.model_dump(mode="json") if hasattr(p, "model_dump") else p for p in payment_infos]
        total_amount_paid = sum(float(payment.get('amount', 0)) for payment in payment_infos_dicts)
        
        final_total_cost = float(temp_total_pur_cost + temp_total_gst_amount)
        charges_infos = data.charges_infos.model_dump(mode="json") if data.charges_infos else (existing_read_doc.get("charges_infos") if existing_read_doc else {})
        transport_ch = float(charges_infos.get("transport_charge", 0) or 0)
        other_ch = float(charges_infos.get("other_charge", 0) or 0)
        calc_infos = data.calculation_infos.model_dump(mode="json") if data.calculation_infos else (existing_read_doc.get("calculations") if existing_read_doc else {})
        distribute_by = str(calc_infos.get("distribute_by", "NONE")).upper() if isinstance(calc_infos, dict) else "NONE"
        if distribute_by == "NONE":
            total_purchase_cost = final_total_cost + transport_ch + other_ch
        else:
            total_purchase_cost = final_total_cost
        
        if round(total_amount_paid, 2) > round(total_purchase_cost, 2):
            from fastapi import HTTPException
            from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Updating Purchase",
                    status_code=400,
                    description=f"Paid amount ({total_amount_paid}) cannot exceed total purchase cost ({total_purchase_cost}).",
                    success=False
                )
            )
        
        for item in data.items:
            prod_doc = product_docs.get(item.product_id) or {}
            type_infos = prod_doc.get("type_infos") or {}
            has_batch = type_infos.get("has_batch") if type_infos and "has_batch" in type_infos else prod_doc.get("has_batch", False)
            has_serialno = type_infos.get("has_serialno") if type_infos and "has_serialno" in type_infos else prod_doc.get("has_serialno", False)
            has_variant = type_infos.get("has_variant") if type_infos and "has_variant" in type_infos else prod_doc.get("has_variant", False)
            
            if not has_batch:
                item.batch_infos = None
            if not has_serialno:
                item.serialno_numbers = []

            pur_item_id = item.id
            is_new_item = not pur_item_id or pur_item_id not in mapped_items

            # If the incoming item has no ID (or ID not in DB), check if an existing DB item
            # has the same product_id / variant_id / batch_id combo.  If so, treat it as an
            # UPDATE of that existing item rather than creating a duplicate new record.
            if is_new_item:
                inc_batch_id_check = (item.batch_infos.id if item.batch_infos else None) if has_batch else None
                inc_variant_id_check = item.variant_id if has_variant else None
                combo_key_check = (item.product_id, inc_variant_id_check, inc_batch_id_check)
                matching_db_item = mapped_items_by_product_combo.get(combo_key_check)
                if matching_db_item:
                    # Redirect to update path using the existing DB item's ID
                    pur_item_id = matching_db_item.id
                    is_new_item = False
                    ic(f"Redirecting item {item.product_id} from NEW to UPDATE using existing item id {pur_item_id}")

            db_item_local = mapped_items.get(pur_item_id) if not is_new_item else None
            item_gst = item.gst or (db_item_local.gst if db_item_local else (prod_doc.get("gst") or "0%"))
            
            if is_new_item:
                pur_item_id = generate_uuid()
                prev_batch_id = item.batch_infos.id if item.batch_infos else None
                prev_variant_id = item.variant_id
                prev_serialno_numbers = set()
                prev_stocks = 0.0
                target_stock_infos = {}
                b_id = item.batch_infos.id if item.batch_infos else None
                b_name = item.batch_infos.name if item.batch_infos else None
                
                if has_variant and prev_variant_id:
                    variants = prod_doc.get("variants") or {}
                    variant_data = {}
                    if isinstance(variants, dict):
                        variant_data = variants.get(prev_variant_id) or {}
                    elif isinstance(variants, list):
                        variant_data = next((v for v in variants if isinstance(v, dict) and v.get("id") == prev_variant_id), {})
                    
                    if has_batch:
                        batches = variant_data.get("batch_infos") or []
                        matched_b = next((b for b in batches if isinstance(b, dict) and ((b_id and b.get("id") == b_id) or (b_name and b.get("name") == b_name))), {})
                        if matched_b:
                            prev_batch_id = matched_b.get("id") or b_id
                        target_stock_infos = matched_b.get("stock_infos") or matched_b.get("stocks_infos") or {}
                        if not prev_batch_id and item.batch_infos:
                            prev_batch_id = item.batch_infos.id or item.batch_infos.name
                    else:
                        target_stock_infos = variant_data.get("stock_infos") or variant_data.get("stocks_infos") or {}
                elif has_batch:
                    batches = prod_doc.get("batch_infos") or []
                    matched_b = next((b for b in batches if isinstance(b, dict) and ((b_id and b.get("id") == b_id) or (b_name and b.get("name") == b_name))), {})
                    if matched_b:
                        prev_batch_id = matched_b.get("id") or b_id
                    target_stock_infos = matched_b.get("stock_infos") or matched_b.get("stocks_infos") or {}
                    if not prev_batch_id and item.batch_infos:
                        prev_batch_id = item.batch_infos.id or item.batch_infos.name
                else:
                    target_stock_infos = prod_doc.get("stock_infos") or prod_doc.get("stocks_infos") or {}
                
                prev_stocks_before = float(target_stock_infos.get("physical_stocks") if target_stock_infos.get("physical_stocks") is not None else (target_stock_infos.get("stocks") or 0.0))
                prev_stocks_after = prev_stocks_before + item.stock_infos.stocks
                prev_stl = None
                prev_rop = None
                prev_pricing = None
                prev_gst_infos = pur_get_res.gst_infos
                
                stock_toupdate = item.stock_infos.stocks
                stock_diff = stock_toupdate
            else:
                db_item = mapped_items[pur_item_id]
                old_product_id = db_item.product_id

                if item.product_id != old_product_id:
                    old_batch_id = db_item.batch_id
                    if not old_batch_id and existing_read_doc:
                        for ex_itm in existing_read_doc.get("items", []):
                            if ex_itm.get("id") == db_item.id or ex_itm.get("product_id") == old_product_id:
                                if ex_itm.get("batch_infos"):
                                    old_batch_id = ex_itm["batch_infos"].get("id")
                                    break
                    old_prod_doc = product_docs.get(old_product_id) or {}
                    old_type_infos = old_prod_doc.get("type_infos") or {}
                    old_has_batch = old_type_infos.get("has_batch", False)
                    old_has_variant = old_type_infos.get("has_variant", False)
                    if not old_batch_id and old_has_batch:
                        if old_has_variant and db_item.variant_id:
                            variants = old_prod_doc.get("variants") or {}
                            variant_data = {}
                            if isinstance(variants, dict):
                                variant_data = variants.get(db_item.variant_id) or {}
                            elif isinstance(variants, list):
                                for v in variants:
                                    if v.get("id") == db_item.variant_id:
                                        variant_data = v
                                        break
                            batches_list = variant_data.get("batch_infos") or []
                        else:
                            batches_list = old_prod_doc.get("batch_infos") or []
                        if batches_list:
                            old_batch_id = batches_list[0].get("id")

                    # Check stock sufficiency for old product before reverting
                    old_target_stock_infos = {}
                    if old_has_variant and db_item.variant_id:
                        variants = old_prod_doc.get("variants") or {}
                        variant_data = {}
                        if isinstance(variants, dict):
                            variant_data = variants.get(db_item.variant_id) or {}
                        elif isinstance(variants, list):
                            for v in variants:
                                if v.get("id") == db_item.variant_id:
                                    variant_data = v
                                    break
                        if old_has_batch and old_batch_id:
                            batches_list = variant_data.get("batch_infos") or []
                            for b in batches_list:
                                if b.get("id") == old_batch_id or b.get("name") == old_batch_id:
                                    old_target_stock_infos = b.get("stock_infos") or {}
                                    break
                        else:
                            old_target_stock_infos = variant_data.get("stock_infos") or {}
                    elif old_has_batch and old_batch_id:
                        batches_list = old_prod_doc.get("batch_infos") or []
                        for b in batches_list:
                            if b.get("id") == old_batch_id or b.get("name") == old_batch_id:
                                old_target_stock_infos = b.get("stock_infos") or {}
                                break
                    else:
                        old_target_stock_infos = old_prod_doc.get("stock_infos") or {}

                    old_physical_stock = float(old_target_stock_infos.get("physical_stocks") or 0.0)
                    old_purchased_qty = float(db_item.stocks or 0.0)

                    if old_physical_stock < old_purchased_qty:
                        from fastapi import HTTPException
                        from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Error : Updating Purchase",
                                status_code=400,
                                description=f"Cannot remove product '{old_product_id}' because current physical stock ({old_physical_stock}) is less than purchased stock ({old_purchased_qty}) to revert.",
                                success=False
                            )
                        )

                    old_sn_infos = []
                    if old_has_variant and db_item.variant_id:
                        variants = old_prod_doc.get("variants") or {}
                        variant_data = {}
                        if isinstance(variants, dict):
                            variant_data = variants.get(db_item.variant_id) or {}
                        elif isinstance(variants, list):
                            for v in variants:
                                if v.get("id") == db_item.variant_id:
                                    variant_data = v
                                    break
                        if old_has_batch and old_batch_id:
                            batches_list = variant_data.get("batch_infos") or []
                            batch_data = {}
                            for b in batches_list:
                                if b.get("id") == old_batch_id or b.get("name") == old_batch_id:
                                    batch_data = b
                                    break
                            old_prod_sns = batch_data.get("serialno_infos") or []
                        else:
                            old_prod_sns = variant_data.get("serialno_infos") or []
                    elif old_has_batch and old_batch_id:
                        batches_list = old_prod_doc.get("batch_infos") or []
                        batch_data = {}
                        for b in batches_list:
                            if b.get("id") == old_batch_id or b.get("name") == old_batch_id:
                                batch_data = b
                                break
                        old_prod_sns = batch_data.get("serialno_infos") or []
                    else:
                        old_prod_sns = old_prod_doc.get("serialno_infos") or []
                    old_sn_map = {sn.get("name"): sn.get("id") for sn in old_prod_sns if isinstance(sn, dict) and sn.get("name")}
                    for sn in (db_item.serial_numbers or []):
                        sn_name, sn_id = extract_sn_info(sn)
                        resolved_id = sn_id or old_sn_map.get(sn_name)
                        if sn_name:
                            if resolved_id:
                                old_sn_infos.append({"id": resolved_id, "name": sn_name})
                            else:
                                old_sn_infos.append({"name": sn_name})

                    # Reverse stock for old product
                    inventory_toupdate.append({
                        'shop_id': data.shop_id,
                        'product_id': old_product_id,
                        'variant_id': db_item.variant_id,
                        'batch_infos': {'id': old_batch_id} if old_batch_id else None,
                        'serialno_infos': old_sn_infos,
                        'storage_location': db_item.storage_locations[0].name if db_item.storage_locations else None,
                        'reorder_point': db_item.reorder_point[0].reorder_point if db_item.reorder_point else None,
                        'gst': db_item.gst,
                        'buy_price': db_item.pricing_infos[0].buy_price if db_item.pricing_infos else 0.0,
                        'sell_price': db_item.pricing_infos[0].sell_price if db_item.pricing_infos else 0.0,
                        'stocks': db_item.stocks,
                        'type': 'DECREMENT',
                        "entity_name": 'PURCHASE_UPDATE',
                        "entity_id": effective_pur_identifier,
                        'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                    })

                    # Resolve batch_id and variant_id for the NEW product
                    prev_variant_id = item.variant_id
                    prev_batch_id = item.batch_infos.id if item.batch_infos else None
                    if has_batch:
                        b_id = item.batch_infos.id if item.batch_infos else None
                        b_name = item.batch_infos.name if item.batch_infos else None
                        if has_variant and prev_variant_id:
                            variants = prod_doc.get("variants") or {}
                            variant_data = {}
                            if isinstance(variants, dict):
                                variant_data = variants.get(prev_variant_id) or {}
                            elif isinstance(variants, list):
                                for v in variants:
                                    if v.get("id") == prev_variant_id:
                                        variant_data = v
                                        break
                            batches_list = variant_data.get("batch_infos") or []
                        else:
                            batches_list = prod_doc.get("batch_infos") or []
                        for b in batches_list:
                            if (b_id and b.get("id") == b_id) or (b_name and b.get("name") == b_name):
                                prev_batch_id = b.get("id") or b_id
                                break

                    # Get current stock in inventory of the NEW product before incrementing
                    new_target_stock_infos = {}
                    if has_variant and prev_variant_id:
                        variants = prod_doc.get("variants") or {}
                        variant_data = {}
                        if isinstance(variants, dict):
                            variant_data = variants.get(prev_variant_id) or {}
                        elif isinstance(variants, list):
                            for v in variants:
                                if v.get("id") == prev_variant_id:
                                    variant_data = v
                                    break
                        if has_batch and prev_batch_id:
                            batches_list = variant_data.get("batch_infos") or []
                            for b in batches_list:
                                if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                    new_target_stock_infos = b.get("stock_infos") or {}
                                    break
                        else:
                            new_target_stock_infos = variant_data.get("stock_infos") or {}
                    elif has_batch and prev_batch_id:
                        for b in prod_doc.get("batch_infos", []):
                            if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                new_target_stock_infos = b.get("stock_infos") or {}
                                break
                    else:
                        new_target_stock_infos = prod_doc.get("stock_infos") or {}

                    prev_stocks_before = float(new_target_stock_infos.get("physical_stocks") or 0.0)
                    prev_stocks = 0.0
                    prev_stocks_after = prev_stocks_before

                    # Increment stock for newly replaced product
                    inventory_toupdate.append({
                        'shop_id': data.shop_id,
                        'product_id': item.product_id,
                        'variant_id': prev_variant_id,
                        'batch_infos': item.batch_infos.model_dump(mode="json") if item.batch_infos else None,
                        'serialno_infos': normalize_serial_numbers(item.serialno_numbers),
                        'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                        'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                        'gst': item_gst,
                        'buy_price': item.pricing_infos.buy_price if item.pricing_infos else 0.0,
                        'sell_price': item.pricing_infos.sell_price if item.pricing_infos else 0.0,
                        'stocks': t_stocks,
                        'type': 'INCREMENT',
                        "entity_name": 'PURCHASE_UPDATE',
                        "entity_id": effective_pur_identifier,
                        'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                    })
                else:
                    prev_batch_id = db_item.batch_id
                    if prev_batch_id:
                        incoming_batch_id = item.batch_infos.id if item.batch_infos else None
                        incoming_batch_name = item.batch_infos.name if item.batch_infos else None
                        
                        existing_read_doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
                        db_batch_name = ""
                        if existing_read_doc and "items" in existing_read_doc:
                            for existing_itm in existing_read_doc["items"]:
                                if existing_itm.get("id") == pur_item_id:
                                    if existing_itm.get("batch_infos"):
                                        db_batch_name = existing_itm["batch_infos"].get("name") or ""
                                    break
                                    
                        if incoming_batch_id and incoming_batch_id != prev_batch_id:
                            ic("Existing batch ID cannot be modified.")
                            return False
                        if db_batch_name and incoming_batch_name and incoming_batch_name != db_batch_name:
                            ic("Existing batch name cannot be modified.")
                            return False

                    prev_variant_id = db_item.variant_id
                    prev_serialno_numbers = set(db_item.serial_numbers or [])
                    prev_stocks = db_item.stocks
                    prev_stocks_before = db_item.stocks_before
                    prev_stocks_after = db_item.stocks_after

                prev_stl = db_item.storage_locations[0] if db_item.storage_locations else None
                prev_rop = db_item.reorder_point[0] if db_item.reorder_point else None
                prev_gst_infos = pur_get_res.gst_infos
                prev_pricing = db_item.pricing_infos[0] if db_item.pricing_infos else None
                
                stock_toupdate = item.stock_infos.stocks
                stock_diff = stock_toupdate - prev_stocks
                if item.product_id == old_product_id and stock_diff < 0:
                    # Check stock sufficiency before decrementing for same product
                    target_stock_infos = {}
                    if has_variant and prev_variant_id:
                        variants = prod_doc.get("variants") or {}
                        variant_data = {}
                        if isinstance(variants, dict):
                            variant_data = variants.get(prev_variant_id) or {}
                        elif isinstance(variants, list):
                            for v in variants:
                                if v.get("id") == prev_variant_id:
                                    variant_data = v
                                    break
                        if has_batch and prev_batch_id:
                            batches_list = variant_data.get("batch_infos") or []
                            for b in batches_list:
                                if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                    target_stock_infos = b.get("stock_infos") or {}
                                    break
                        else:
                            target_stock_infos = variant_data.get("stock_infos") or {}
                    elif has_batch and prev_batch_id:
                        for b in prod_doc.get("batch_infos", []):
                            if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                target_stock_infos = b.get("stock_infos") or {}
                                break
                    else:
                        target_stock_infos = prod_doc.get("stock_infos") or {}

                    physical_stock = float(target_stock_infos.get("physical_stocks") or 0.0)
                    if physical_stock < abs(stock_diff):
                        from fastapi import HTTPException
                        from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Error : Updating Purchase",
                                status_code=400,
                                description=f"Cannot decrease stock for product '{item.product_id}' because current physical stock ({physical_stock}) is less than stock difference ({abs(stock_diff)}) to revert.",
                                success=False
                            )
                        )

            # Validate serial numbers quantity matching total stock
            norm_new_serials = normalize_serial_numbers(item.serialno_numbers)
            if has_serialno and len(norm_new_serials) != stock_toupdate:
                ic("Invalid Serial Numbers count", len(norm_new_serials), stock_toupdate)
                return False

            curr_variant_id = item.variant_id if item.variant_id is not None else prev_variant_id
            curr_batch_id = (item.batch_infos.id if item.batch_infos else getattr(item, 'batch_id', None)) or prev_batch_id

            if is_new_item:
                items_toadd.append(
                    PurchaseItems(
                        id=pur_item_id,
                        purchase_id=data.id,
                        product_id=item.product_id,
                        variant_id=curr_variant_id,
                        batch_id=curr_batch_id,
                        gst=item_gst,
                        stocks=item.stock_infos.stocks,
                        stocks_before=prev_stocks_before,
                        stocks_after=prev_stocks_after,
                        serial_numbers=norm_new_serials
                    )
                )
            else:
                items_toupdate.append(
                    UpdatePurchaseItemsDbSchema(
                        id=pur_item_id,
                        product_id=item.product_id,
                        variant_id=curr_variant_id,
                        batch_id=curr_batch_id,
                        gst=item_gst,
                        stocks=item.stock_infos.stocks,
                        stocks_before=prev_stocks_before,
                        stocks_after=prev_stocks_before + item.stock_infos.stocks,
                        serial_numbers=norm_new_serials
                    )
                )

            buy_price_val = item.pricing_infos.buy_price if item.pricing_infos else (prev_pricing.buy_price if prev_pricing else 0.0)
            sell_price_val = item.pricing_infos.sell_price if item.pricing_infos else (prev_pricing.sell_price if prev_pricing else 0.0)

            if is_new_item:
                pricing_toadd.append(
                    PurchaseItemsPricing(
                        purchase_id=data.id,
                        purchase_item_id=pur_item_id,
                        buy_price=buy_price_val,
                        sell_price=sell_price_val
                    )
                )
            else:
                if item.pricing_infos:
                    pricing_toupdate.append(
                        UpdatePurchasePricingDbSchema(
                            purchase_id=data.id,
                            purchase_item_id=pur_item_id,
                            buy_price=buy_price_val,
                            sell_price=sell_price_val
                        )
                    )

            if item.storage_location_infos:
                if is_new_item:
                    stl_toadd.append(
                        PurchaseItemsStoragelocation(
                            purchase_item_id=pur_item_id,
                            purchase_id=data.id,
                            name=item.storage_location_infos.name
                        )
                    )
                else:
                    if prev_stl:
                        stl_toupdate.append(
                            UpdateStorageLocationDbSchema(
                                purchase_item_id=pur_item_id,
                                purchase_id=data.id,
                                name=item.storage_location_infos.name
                            )
                        )
                    else:
                        stl_toadd.append(
                            PurchaseItemsStoragelocation(
                                purchase_item_id=pur_item_id,
                                purchase_id=data.id,
                                name=item.storage_location_infos.name
                            )
                        )

            if item.reorder_point_infos:
                if is_new_item:
                    rop_toadd.append(
                        PurchaseItemsReorderPoint(
                            purchase_item_id=pur_item_id,
                            purchase_id=data.id,
                            reorder_point=item.reorder_point_infos.reorder_point
                        )
                    )
                else:
                    if prev_rop:
                        rop_toupdate.append(
                            UpdateReorderPointDbSchema(
                                purchase_item_id=pur_item_id,
                                purchase_id=data.id,
                                reorder_point=item.reorder_point_infos.reorder_point
                            )
                        )
                    else:
                        rop_toadd.append(
                            PurchaseItemsReorderPoint(
                                purchase_item_id=pur_item_id,
                                purchase_id=data.id,
                                reorder_point=item.reorder_point_infos.reorder_point
                            )
                        )

            # Construct Delta stock adjustments for Inventory updates
            prev_sn_dict = {}
            if not is_new_item and db_item:
                for sn in (db_item.serial_numbers or []):
                    sn_name, sn_id = extract_sn_info(sn)
                    if sn_name:
                        prev_sn_dict[sn_name] = {"id": sn_id, "name": sn_name} if sn_id else {"name": sn_name}

            new_sn_dict = {}
            for sn in norm_new_serials:
                sn_name = sn.get("name") or ""
                if sn_name:
                    new_sn_dict[sn_name] = sn

            added_names = set(new_sn_dict.keys()) - set(prev_sn_dict.keys())
            removed_names = set(prev_sn_dict.keys()) - set(new_sn_dict.keys())

            added_sn_infos = [new_sn_dict[name] for name in added_names]

            if is_new_item:
                inventory_toupdate.append({
                    'shop_id': data.shop_id,
                    'product_id': item.product_id,
                    'variant_id': curr_variant_id,
                    'batch_infos': item.batch_infos.model_dump(mode="json") if item.batch_infos else ({'id': curr_batch_id} if curr_batch_id else None),
                    'serialno_infos': norm_new_serials,
                    'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                    'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                    'gst': item_gst,
                    'buy_price': buy_price_val,
                    'sell_price': sell_price_val,
                    'stocks': stock_toupdate,
                    'type': 'INCREMENT',
                    "entity_name": 'PURCHASE_UPDATE',
                    "entity_id": effective_pur_identifier,
                    'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                })
            else:
                # Standard Delta stock adjustment only when product was NOT replaced (since product replacement handles its own DECREMENT/INCREMENT)
                if item.product_id == old_product_id:
                    # Existing item stock INCREMENT
                    if stock_diff > 0:
                        inventory_toupdate.append({
                            'shop_id': data.shop_id,
                            'product_id': item.product_id,
                            'variant_id': curr_variant_id,
                            'batch_infos': item.batch_infos.model_dump(mode="json") if item.batch_infos else ({'id': curr_batch_id} if curr_batch_id else None),
                            'serialno_infos': added_sn_infos,
                            'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                            'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                            'gst': item_gst,
                            'buy_price': buy_price_val,
                            'sell_price': sell_price_val,
                            'stocks': stock_diff,
                            'type': 'INCREMENT',
                            "entity_name": 'PURCHASE_UPDATE',
                            "entity_id": effective_pur_identifier,
                            'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                        })
                    # Existing item stock DECREMENT
                    elif stock_diff < 0:
                        rem_sn_infos = []
                        if has_variant and prev_variant_id:
                            variants = prod_doc.get("variants") or {}
                            variant_data = {}
                            if isinstance(variants, dict):
                                variant_data = variants.get(prev_variant_id) or {}
                            elif isinstance(variants, list):
                                for v in variants:
                                    if v.get("id") == prev_variant_id:
                                        variant_data = v
                                        break
                            if has_batch and prev_batch_id:
                                batches_list = variant_data.get("batch_infos") or []
                                batch_data = {}
                                for b in batches_list:
                                    if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                        batch_data = b
                                        break
                                cur_prod_sns = batch_data.get("serialno_infos") or []
                            else:
                                cur_prod_sns = variant_data.get("serialno_infos") or []
                        elif has_batch and prev_batch_id:
                            batches_list = prod_doc.get("batch_infos") or []
                            batch_data = {}
                            for b in batches_list:
                                if b.get("id") == prev_batch_id or b.get("name") == prev_batch_id:
                                    batch_data = b
                                    break
                            cur_prod_sns = batch_data.get("serialno_infos") or []
                        else:
                            cur_prod_sns = prod_doc.get("serialno_infos") or []
                        cur_sn_map = {sn.get("name"): sn.get("id") for sn in cur_prod_sns if isinstance(sn, dict) and sn.get("name")}
                        for sn_name in removed_names:
                            prev_sn_obj = prev_sn_dict.get(sn_name) or {}
                            sn_id = prev_sn_obj.get("id") or cur_sn_map.get(sn_name)
                            if sn_id:
                                rem_sn_infos.append({"id": sn_id, "name": sn_name})
                            else:
                                rem_sn_infos.append({"name": sn_name})

                        inventory_toupdate.append({
                            'shop_id': data.shop_id,
                            'product_id': item.product_id,
                            'variant_id': db_item.variant_id if db_item else prev_variant_id,
                            'batch_infos': {'id': db_item.batch_id} if (db_item and db_item.batch_id) else ({'id': prev_batch_id} if prev_batch_id else None),
                            'serialno_infos': rem_sn_infos,
                            'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                            'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                            'gst': item_gst,
                            'buy_price': buy_price_val,
                            'sell_price': sell_price_val,
                            'stocks': abs(stock_diff),
                            'type': 'DECREMENT',
                            "entity_name": 'PURCHASE_UPDATE',
                            "entity_id": effective_pur_identifier,
                            'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                        })
                    # If stock quantity is unchanged, but serial numbers were swapped/replaced or just prices updated:
                    else:
                        if added_sn_infos:
                            inventory_toupdate.append({
                                'shop_id': data.shop_id,
                                'product_id': item.product_id,
                                'variant_id': curr_variant_id,
                                'batch_infos': item.batch_infos.model_dump(mode="json") if item.batch_infos else ({'id': curr_batch_id} if curr_batch_id else None),
                                'serialno_infos': added_sn_infos,
                                'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                                'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                                'gst': item_gst,
                                'buy_price': buy_price_val,
                                'sell_price': sell_price_val,
                                'stocks': 0.0,
                                'type': 'INCREMENT',
                                "entity_name": 'PURCHASE_UPDATE',
                                "entity_id": effective_pur_identifier,
                                'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                            })
                        if removed_names:
                            rem_swapped_infos = []
                            for sn_name in removed_names:
                                prev_sn_obj = prev_sn_dict.get(sn_name) or {}
                                sn_id = prev_sn_obj.get("id")
                                if sn_id:
                                    rem_swapped_infos.append({"id": sn_id, "name": sn_name})
                                else:
                                    rem_swapped_infos.append({"name": sn_name})
                            inventory_toupdate.append({
                                'shop_id': data.shop_id,
                                'product_id': item.product_id,
                                'variant_id': db_item.variant_id if db_item else prev_variant_id,
                                'batch_infos': {'id': db_item.batch_id} if (db_item and db_item.batch_id) else ({'id': prev_batch_id} if prev_batch_id else None),
                                'serialno_infos': rem_swapped_infos,
                                'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                                'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                                'gst': item_gst,
                                'buy_price': buy_price_val,
                                'sell_price': sell_price_val,
                                'stocks': 0.0,
                                'type': 'DECREMENT',
                                "entity_name": 'PURCHASE_UPDATE',
                                "entity_id": effective_pur_identifier,
                                'create_stock_mov_adj': True, 'user_infos': current_user_ctx.get(), 'user_info': current_user_ctx.get()
                            })
                        if not added_sn_infos and not removed_names:
                            # Update prices and details even if stock quantity is unchanged
                            inventory_toupdate.append({
                                'shop_id': data.shop_id,
                                'product_id': item.product_id,
                                'variant_id': curr_variant_id,
                                'batch_infos': item.batch_infos.model_dump(mode="json") if item.batch_infos else ({'id': curr_batch_id} if curr_batch_id else None),
                                'serialno_infos': [],
                                'storage_location': item.storage_location_infos.name if item.storage_location_infos else None,
                                'reorder_point': item.reorder_point_infos.reorder_point if item.reorder_point_infos else None,
                                'gst': item_gst,
                                'buy_price': buy_price_val,
                                'sell_price': sell_price_val,
                                'stocks': 0.0,
                                'type': 'INCREMENT',
                                "entity_name": 'PURCHASE_UPDATE',
                                "entity_id": effective_pur_identifier,
                                'create_stock_mov_adj': False
                            })

            effective_gst_infos = getattr(data, "gst_infos", None) or prev_gst_infos
            gst_type = ""
            if effective_gst_infos:
                if isinstance(effective_gst_infos, dict):
                    gst_type = effective_gst_infos.get('type') or ""
                else:
                    gst_type = getattr(effective_gst_infos, 'type', '') or ""
            if not gst_type:
                gst_type = "EXCLUSIVE"

            gst_rate = 0.0
            if item_gst and item_gst.endswith('%'):
                try:
                    gst_rate = float(item_gst[:-1]) / 100.0
                except ValueError:
                    gst_rate = 0.0

            if str(gst_type).upper() == "INCLUSIVE":
                line_total = round(stock_toupdate * (buy_price_val * (1.0 + gst_rate)), 2)
                line_taxable = round(line_total / (1.0 + gst_rate), 2)
                line_gst = round(line_total - line_taxable, 2)
            else:
                line_taxable = round(stock_toupdate * buy_price_val, 2)
                line_gst = round(line_taxable * gst_rate, 2)

            item_infos['total_pur_stocks'] += stock_toupdate
            item_infos['total_pur_cost'] += line_taxable
            item_infos['total_gst_amount'] += line_gst
            item_infos['total_pur_items'] += 1

        old_version = getattr(pur_get_res, "version", "v1") or "v1"
        def increment_version(version_str: str) -> str:
            if not version_str or not version_str.startswith('v'):
                return 'v2'
            try:
                num = int(version_str[1:])
                return f"v{num + 1}"
            except ValueError:
                return 'v2'
        new_version = increment_version(old_version)

        effective_supplier_id = data.supplier_id if data.supplier_id else pur_get_res.supplier_id
        effective_invoice_no = data.invoice_no if data.invoice_no is not None else pur_get_res.invoice_no
        effective_notes = data.notes if data.notes is not None else getattr(pur_get_res, 'notes', None)
        effective_status = data.status or pur_get_res.status
        effective_date = data.purchase_date or pur_get_res.date

        purchase_toadd = UpdatePurchaseDbSchema(
            id=data.id,
            shop_id=data.shop_id,
            supplier_id=effective_supplier_id,
            invoice_no=effective_invoice_no,
            notes=effective_notes,
            status=effective_status,
            date=effective_date,
            item_infos=item_infos,
            version=new_version,
            update_count=new_update_count,
            max_updates=const.PURCHASE_UPDATE_LIMIT,
            calculation_infos=data.calculation_infos,
            charges_infos=data.charges_infos,
            payment_infos=data.payment_infos,
        )

        pur_add_res=await purchase_repo_obj.update_bulk_purchase(data=[purchase_toadd])
        self.session.expire_all()
        ic(pur_add_res)
        if pur_add_res:
            if data.custom_fields:
                cust_obj=await CustomFieldsService(session=self.session).upsert_values(
                data=CreateCustomFieldValueSchema(
                        shop_id=data.shop_id,
                        purchase_id=data.id,
                        value_infos=[
                            {'field_id':id,"value":value}
                            for id,value in data.custom_fields.items()
                        ]
                    )
                )
                ic(cust_obj)
                
            if items_todelete_ids:
                await purchase_repo_obj.delete_bulk_items(items_todelete_ids)
            if items_toadd:
                await purchase_repo_obj.create_bulk_items(data=items_toadd)
            await purchase_repo_obj.update_bulk_item(data=items_toupdate)
            if pricing_toadd:
                await purchase_repo_obj.create_bulk_pricing(data=pricing_toadd)
            if pricing_toupdate:
                await purchase_repo_obj.update_bulk_pricing(data=pricing_toupdate)
            if stl_toadd:
                await purchase_repo_obj.create_bulk_stl(data=stl_toadd)
            if stl_toupdate:
                await purchase_repo_obj.update_bulk_stl(data=stl_toupdate)
            if rop_toadd:
                await purchase_repo_obj.create_bulk_rop(data=rop_toadd)
            if rop_toupdate:
                await purchase_repo_obj.update_bulk_rop(data=rop_toupdate)

        # Update Read DB (MongoDB) and Analytics Event
        try:
            existing_read_doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
            fresh_pur = await purchase_repo_obj.get_purchase_by_id(GetPurchaseByIdSchema(id=data.id, shop_id=data.shop_id))
            
            existing_items_map = {}
            if existing_read_doc and "items" in existing_read_doc:
                for itm in existing_read_doc["items"]:
                    existing_items_map[itm["id"]] = itm
                    
            effective_gst_infos = getattr(data, "gst_infos", None) or (existing_read_doc.get("gst_infos") if existing_read_doc else None)
            gst_type = ""
            if effective_gst_infos:
                if isinstance(effective_gst_infos, dict):
                    gst_type = effective_gst_infos.get('type') or ""
                else:
                    gst_type = getattr(effective_gst_infos, 'type', '') or ""
            if not gst_type:
                gst_type = "EXCLUSIVE"

            read_items = []
            total_pur_cost = 0.0
            total_pur_stocks = 0.0
            total_gst_amount = 0.0
            
            for db_item in fresh_pur.items:
                item_id = db_item.id
                existing_item = existing_items_map.get(item_id) or {}
                
                prod_doc = product_docs.get(db_item.product_id) or {}
                
                product_name = prod_doc.get("name") or existing_item.get("name") or "Product"
                product_ui_id = prod_doc.get("ui_id") or existing_item.get("ui_id") or "PROD"
                category_infos = prod_doc.get("category_infos") or existing_item.get("category_infos")
                unit_infos = prod_doc.get("unit_infos") or existing_item.get("unit_infos")
                
                buy_price = db_item.pricing_infos[0].buy_price if db_item.pricing_infos else 0.0
                sell_price = db_item.pricing_infos[0].sell_price if db_item.pricing_infos else 0.0
                stocks = db_item.stocks
                
                gst = db_item.gst or "0%"
                gst_rate = 0.0
                if gst and gst.endswith('%'):
                    try:
                        gst_rate = float(gst[:-1]) / 100.0
                    except ValueError:
                        gst_rate = 0.0
                
                if str(gst_type).upper() == "INCLUSIVE":
                    total_amount = round(stocks * (buy_price * (1.0 + gst_rate)), 2)
                    item_taxable = round(total_amount / (1.0 + gst_rate), 2)
                    gst_amt = round(total_amount - item_taxable, 2)
                else:
                    item_taxable = round(stocks * buy_price, 2)
                    gst_amt = round(item_taxable * gst_rate, 2)
                    total_amount = round(item_taxable + gst_amt, 2)

                total_pur_cost += item_taxable
                total_gst_amount += gst_amt
                total_pur_stocks += stocks
                    
                variant_infos_model = None
                resolved_v_id = db_item.variant_id or (existing_item.get("variant_infos", {}).get("id") if existing_item.get("variant_infos") else None)
                if resolved_v_id:
                    variants_raw = prod_doc.get("variants") or {}
                    match_var_name = ""
                    if isinstance(variants_raw, dict):
                        match_var = variants_raw.get(resolved_v_id) or {}
                        match_var_name = match_var.get("name") or ""
                    elif isinstance(variants_raw, list):
                        for v in variants_raw:
                            if v.get("id") == resolved_v_id:
                                match_var_name = v.get("name") or ""
                                break
                    if not match_var_name and existing_item.get("variant_infos"):
                        match_var_name = existing_item["variant_infos"].get("name") or ""
                    variant_infos_model = ReadVariantInfos(
                        id=resolved_v_id,
                        name=match_var_name or "Variant"
                    )
                    
                batch_infos_model = None
                resolved_b_id = db_item.batch_id or (existing_item.get("batch_infos", {}).get("id") if existing_item.get("batch_infos") else None)
                if resolved_b_id or existing_item.get("batch_infos"):
                    batches_list = []
                    if resolved_v_id:
                        variants_raw = prod_doc.get("variants") or {}
                        variant_data = {}
                        if isinstance(variants_raw, dict):
                            variant_data = variants_raw.get(resolved_v_id) or {}
                        elif isinstance(variants_raw, list):
                            for v in variants_raw:
                                if v.get("id") == resolved_v_id:
                                    variant_data = v
                                    break
                        batches_list = variant_data.get("batch_infos") or []
                    else:
                        batches_list = prod_doc.get("batch_infos") or []
                    match_batch = None
                    for b in batches_list:
                        if b.get("id") == resolved_b_id or b.get("name") == resolved_b_id:
                            match_batch = b
                            break
                    if match_batch:
                        batch_infos_model = ReadBatchInfos(
                            id=match_batch.get("id") or resolved_b_id or "",
                            name=match_batch.get("name") or "",
                            mfg_date=str(match_batch.get("manufacturing_date") or match_batch.get("mfg_date") or ""),
                            exp_date=str(match_batch.get("expiry_date") or match_batch.get("exp_date") or "")
                        )
                    elif existing_item.get("batch_infos"):
                        batch_infos_model = ReadBatchInfos(**existing_item["batch_infos"])
                    
                stock_infos_model = ReadStocksInfos(
                    stocks=stocks,
                    stocks_before=db_item.stocks_before,
                    stocks_after=db_item.stocks_after
                )
                
                reorder_point_model = None
                if db_item.reorder_point:
                    reorder_point_model = ReadReorderPointInfos(
                        id=str(db_item.reorder_point[0].id),
                        reorder_point=db_item.reorder_point[0].reorder_point
                    )
                    
                storage_location_model = None
                if db_item.storage_locations:
                    storage_location_model = ReadStorageLocationInfos(
                        id=str(db_item.storage_locations[0].id),
                        name=db_item.storage_locations[0].name
                    )
                    
                read_items.append(
                    PurchaseItemReadModel(
                        id=item_id,
                        product_id=db_item.product_id,
                        ui_id=product_ui_id,
                        name=product_name,
                        category_infos=category_infos,
                        unit_infos=unit_infos,
                        variant_infos=variant_infos_model,
                        batch_infos=batch_infos_model,
                        stocks_infos=stock_infos_model,
                        reorder_point_infos=reorder_point_model,
                        storage_location_infos=storage_location_model,
                        serial_numbers=db_item.serial_numbers or [],
                        sell_price=sell_price,
                        buy_price=buy_price,
                        total_amount=total_amount,
                        gst=gst
                    )
                )
                
            payment_infos = data.payment_infos if data.payment_infos is not None else (existing_read_doc.get("payment_infos") if existing_read_doc else [])
            payment_infos_dicts = [p.model_dump(mode="json") if hasattr(p, "model_dump") else p for p in payment_infos]
            total_amount_paid = sum(float(payment.get('amount', 0)) for payment in payment_infos_dicts)
            
            final_total_cost = float(total_pur_cost + total_gst_amount)
            charges_infos = data.charges_infos.model_dump(mode="json") if data.charges_infos else (existing_read_doc.get("charges_infos") if existing_read_doc else {})
            transport_ch = float(charges_infos.get("transport_charge", 0) or 0)
            other_ch = float(charges_infos.get("other_charge", 0) or 0)
            calc_infos = data.calculation_infos.model_dump(mode="json") if data.calculation_infos else (existing_read_doc.get("calculations") if existing_read_doc else {})
            distribute_by = str(calc_infos.get("distribute_by", "NONE")).upper() if isinstance(calc_infos, dict) else "NONE"
            if distribute_by == "NONE":
                total_purchase_cost = final_total_cost + transport_ch + other_ch
            else:
                total_purchase_cost = final_total_cost
            
            if round(total_amount_paid, 2) > round(total_purchase_cost, 2):
                from fastapi import HTTPException
                from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
                raise HTTPException(
                    status_code=400,
                    detail=ErrorResponseTypDict(
                        msg="Error : Updating Purchase",
                        status_code=400,
                        description=f"Paid amount ({total_amount_paid}) cannot exceed total purchase cost ({total_purchase_cost}).",
                        success=False
                    )
                )
                
            outstanding_amount = max(0.0, round(total_purchase_cost - total_amount_paid, 2))
            
            if outstanding_amount == 0:
                outstanding_status = "COMPLETED"
            elif total_amount_paid == 0:
                outstanding_status = "NOT-PAID"
            else:
                outstanding_status = "PARTIALY-PAID"
                
            supplier_id = fresh_pur.supplier_id
            supplier_name = await get_supplier_name(fresh_pur.shop_id, supplier_id)
            supplier_info = SupplierInfo(supplier_id=supplier_id, supplier_name=supplier_name)
            
            cf_dict = {}
            cf_data = data.custom_fields or (existing_read_doc.get("custom_fields") if existing_read_doc else {})
            if isinstance(cf_data, dict):
                if "values" in cf_data:
                    for v in cf_data.get("values"):
                        if "field_name" in v and "value" in v:
                            cf_dict[v["field_name"]] = v["value"]
                else:
                    cf_dict = cf_data

            gst_infos_val = data.gst_infos.model_dump(mode="json") if data.gst_infos else (existing_read_doc.get("gst_infos") if existing_read_doc else (fresh_pur.gst_infos if hasattr(fresh_pur, 'gst_infos') and fresh_pur.gst_infos else {}))

            raw_created_at = existing_read_doc.get("created_at") if existing_read_doc else None
            import datetime
            if isinstance(raw_created_at, str):
                try:
                    c_at = datetime.datetime.fromisoformat(raw_created_at.replace("Z", "+00:00"))
                except Exception:
                    c_at = fresh_pur.created_at or datetime.datetime.utcnow()
            elif isinstance(raw_created_at, datetime.datetime):
                c_at = raw_created_at
            else:
                c_at = fresh_pur.created_at or datetime.datetime.utcnow()
                    
            purchase_read_model = PurchaseReadModel(
                purchase_id=fresh_pur.id,
                ui_id=fresh_pur.ui_id,
                invoice_no=fresh_pur.invoice_no or "",
                notes=getattr(fresh_pur, 'notes', None) or effective_notes,
                shop_id=fresh_pur.shop_id,
                purchase_date=fresh_pur.date,
                supplier=supplier_info,
                payment_infos=payment_infos_dicts,
                charges_infos=charges_infos,
                gst_infos=gst_infos_val,
                payment_status=outstanding_status,
                outstanding_amount=outstanding_amount,
                calculations=data.calculation_infos.model_dump(mode="json") if data.calculation_infos else (existing_read_doc.get("calculations") if existing_read_doc else {}),
                custom_fields=cf_dict,
                items=read_items,
                item_infos={
                    'total_pur_items': len(read_items),
                    'total_pur_stocks': total_pur_stocks,
                    'total_pur_cost': total_pur_cost,
                    'total_gst_amount': total_gst_amount
                },
                version=new_version,
                update_count=new_update_count,
                max_updates=const.PURCHASE_UPDATE_LIMIT,
                can_update=(new_update_count < const.PURCHASE_UPDATE_LIMIT),
                paid_amount=total_amount_paid,
                added_by=existing_read_doc.get("added_by") if existing_read_doc else None,
                user_id=existing_read_doc.get("user_id") if existing_read_doc else None,
                user_name=existing_read_doc.get("user_name") if existing_read_doc else None,
                user_email=existing_read_doc.get("user_email") if existing_read_doc else None,
                user_role=existing_read_doc.get("user_role") if existing_read_doc else None,
                user_info=existing_read_doc.get("user_info") if existing_read_doc else None,
                created_at=c_at,
                updated_at=datetime.datetime.utcnow()
            )
            
            # Save history copy to PG
            await purchase_repo_obj.create_history(
                purchase_id=fresh_pur.id,
                version=new_version,
                purchase_data=purchase_read_model.model_dump(mode="json", exclude={"history"})
            )
            
            await PurchaseReadDbRepo.update_purchase_with_history(purchase_read_model.model_dump(mode="json"), new_version)
            
            # Send delta analytics event
            try:
                from messaging.main import RabbitMQMessagingConfig
                rabbitmq_msg_obj = RabbitMQMessagingConfig()
                
                old_supplier_id = original_supplier_id
                old_outstanding = original_outstanding
                new_outstanding = outstanding_amount

                # Handle Supplier Transfer if Supplier ID Changed
                if old_supplier_id and supplier_id and old_supplier_id != supplier_id:
                    # 1. Reverse/remove outstanding and clear history from previous supplier
                    try:
                        old_supplier_payload = {
                            "id": old_supplier_id,
                            "shop_id": fresh_pur.shop_id,
                            "outstanding_infos": {
                                "amount": float(old_outstanding)
                            },
                            "type": "DECREMENT",
                            "entity_name": "purchase",
                            "entity_id": fresh_pur.id,
                            "invoice_no": effective_invoice_no,
                            "clear_entity_history": True,
                            "notes": "transferred outstanding to new supplier",
                            "from_purchase_service": True
                        }
                        await rabbitmq_msg_obj.publish_event(
                            routing_key="suppliers.service.routing.key",
                            exchange_name="suppliers.service.exchange",
                            payload=old_supplier_payload,
                            headers={
                                "entity_name": "update_supllier_outstanding",
                                "service_name": "SUPPLIERS",
                                "saga_id": "none",
                                "reply_key": "none",
                                "reply_exchange": "none",
                                "reply_entity_name": "none",
                                "body": old_supplier_payload
                            }
                        )
                    except Exception as e:
                        ic(f"Failed to publish old supplier outstanding decrement: {e}")

                    # 2. Add full new outstanding & payment history to new supplier
                    if new_outstanding > 0 or total_amount_paid > 0:
                        try:
                            payment_method_str = "N/A"
                            if payment_infos_dicts:
                                last_pay = payment_infos_dicts[-1]
                                payment_method_str = last_pay.get("mode") or last_pay.get("method") or "N/A"
                                if hasattr(payment_method_str, "value"):
                                    payment_method_str = payment_method_str.value

                            invoice_ref = getattr(fresh_pur, "invoice_no", None) or fresh_pur.ui_id
                            new_supplier_payload = {
                                "id": supplier_id,
                                "shop_id": fresh_pur.shop_id,
                                "outstanding_infos": {
                                    "amount": float(new_outstanding)
                                },
                                "type": "INCREMENT",
                                "entity_name": "purchase",
                                "entity_id": fresh_pur.id,
                                "invoice_no": str(getattr(fresh_pur, "invoice_no", None) or ""),
                                "payment_method": str(payment_method_str),
                                "cleared_amount": float(total_amount_paid),
                                "outstanding_amount": float(new_outstanding),
                                "notes": f"Purchase {invoice_ref} transferred from previous supplier",
                                "from_purchase_service": True
                            }
                            await rabbitmq_msg_obj.publish_event(
                                routing_key="suppliers.service.routing.key",
                                exchange_name="suppliers.service.exchange",
                                payload=new_supplier_payload,
                                headers={
                                    "entity_name": "update_supllier_outstanding",
                                    "service_name": "SUPPLIERS",
                                    "saga_id": "none",
                                    "reply_key": "none",
                                    "reply_exchange": "none",
                                    "reply_entity_name": "none",
                                    "body": new_supplier_payload
                                }
                            )
                        except Exception as e:
                            ic(f"Failed to publish new supplier outstanding increment: {e}")

                    # Recalculate supplier stats for both old and new supplier
                    import asyncio
                    from infras.read_db.repos.purchase_repo import SupplierStatsReadDbRepo
                    asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(fresh_pur.shop_id, old_supplier_id))
                    asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(fresh_pur.shop_id, supplier_id))

                else:
                    paid_diff = round(float(total_amount_paid) - float(original_paid_amount), 2)
                    outstanding_diff = round(float(new_outstanding) - float(old_outstanding), 2)

                    if paid_diff != 0 or outstanding_diff != 0:
                        last_payment = payment_infos_dicts[-1] if payment_infos_dicts else {}
                        pay_method = last_payment.get("mode") or last_payment.get("method") or "ADJUSTMENT"
                        if hasattr(pay_method, "value"):
                            pay_method = pay_method.value
                        ref_no = last_payment.get("reference_no") or last_payment.get("ref_no") or last_payment.get("transaction_no") or getattr(data, "notes", None) or ""
                        ref_suffix = f" (Txn/Ref: {ref_no})" if ref_no and "Txn/Ref" not in str(last_payment.get("notes") or "") else ""
                        invoice_ref = getattr(fresh_pur, 'invoice_no', None) or getattr(fresh_pur, 'ui_id', '') or ''

                        # Supplier total outstanding always changes by exact outstanding_diff
                        if outstanding_diff > 0:
                            update_type = "INCREMENT"
                            diff_amount = outstanding_diff
                        elif outstanding_diff < 0:
                            update_type = "DECREMENT"
                            diff_amount = abs(outstanding_diff)
                        else:
                            update_type = "INCREMENT"
                            diff_amount = 0.0

                        if paid_diff < 0:
                            notes_str = f"Payment reduced by {abs(paid_diff):.2f} (Paid: {float(total_amount_paid):.2f}) for purchase {invoice_ref}"
                            cleared_amt = 0.0
                        elif paid_diff > 0:
                            notes_str = last_payment.get("notes") or f"Purchase correction of {paid_diff:.2f} for purchase {invoice_ref}"
                            if ref_suffix and ref_suffix not in notes_str:
                                notes_str += ref_suffix
                            cleared_amt = float(paid_diff)
                        elif outstanding_diff > 0:
                            notes_str = f"Purchase updated (cost increased by {outstanding_diff:.2f}) for purchase {invoice_ref}"
                            cleared_amt = 0.0
                        else:
                            notes_str = f"Purchase updated (cost reduced by {abs(outstanding_diff):.2f}) for purchase {invoice_ref}"
                            cleared_amt = 0.0

                        try:
                            supplier_payload = {
                                "id": supplier_id,
                                "shop_id": fresh_pur.shop_id,
                                "outstanding_infos": {
                                    "amount": float(diff_amount)
                                },
                                "type": update_type,
                                "entity_name": "purchase",
                                "entity_id": fresh_pur.id,
                                "invoice_no": getattr(fresh_pur, "invoice_no", None),
                                "payment_method": str(pay_method),
                                "notes": notes_str,
                                "cleared_amount": cleared_amt,
                                "outstanding_amount": float(new_outstanding),
                                "from_purchase_service": True
                            }
                            await rabbitmq_msg_obj.publish_event(
                                routing_key="suppliers.service.routing.key",
                                exchange_name="suppliers.service.exchange",
                                payload=supplier_payload,
                                headers={
                                    "entity_name": "update_supllier_outstanding",
                                    "service_name": "SUPPLIERS",
                                    "saga_id": "none",
                                    "reply_key": "none",
                                    "reply_exchange": "none",
                                    "reply_entity_name": "none",
                                    "body": supplier_payload
                                }
                            )
                        except Exception as e:
                            ic(f"Failed to publish supplier outstanding update: {e}")

                delta_outstanding = new_outstanding - old_outstanding
                
                old_items_map = {}
                if existing_read_doc and "items" in existing_read_doc:
                    for itm in existing_read_doc["items"]:
                        key = (itm["product_id"], itm.get("variant_infos", {}).get("id") if itm.get("variant_infos") else None, itm.get("batch_infos", {}).get("id") if itm.get("batch_infos") else None)
                        old_items_map[key] = itm
                        
                analytics_payload = {
                    "shop_id": fresh_pur.shop_id,
                    "entity_name": "PURCHASE",
                    "entity_id": str(fresh_pur.id),
                    "action": "UPDATE"
                }
                
                await rabbitmq_msg_obj.publish_event(
                    routing_key="analytics.service.routing.key",
                    exchange_name="analytics.service.exchange",
                    payload=analytics_payload,
                    headers={
                        "entity_name": "purchase_event",
                        "service_name": "ANALYTICS",
                        "saga_id": "none",
                        "reply_key": "none",
                        "reply_exchange": "none",
                        "reply_entity_name": "none",
                        "body": analytics_payload
                    }
                )
            except Exception as e:
                ic(f"Failed to publish analytics update event: {e}")
                
        except Exception as e:
            ic(f"Failed to update MongoDB Read DB: {e}")

        # Saga Product update emission
        if inventory_toupdate:
            routing_key = "products.service.routing.key"
            exchange_name = "products.service.exchange"
            entity_name = "update_bulk_prodinv"
            service_name = "PRODUCTS"


            saga_id:str=generate_uuid()
            steps={
                "PRODUCT_VERIFY_UPDATE":SagaStepsValueEnum.PENDING
            }

            saga_data={"purchase":data.model_dump(mode="json"), "user_infos": current_user_ctx.get(), "user_info": current_user_ctx.get()}
            await SagaProducer.emit(
                saga_payload=CreateSagaStateSchema(
                    id=saga_id,
                    status=SagaStatusEnum.IN_PROGRESS,
                    type="PURCHASE_UPDATED",
                    steps=steps,
                    execution=SagaStateExecutionTypDict(
                        step="PRODUCT_VERIFY_UPDATE",
                        service=service_name
                    ),
                    data=saga_data
                ),
                routing_key=routing_key,
                exchange_name=exchange_name,
                headers={
                    "reply_key":"None",
                    "reply_exchange":"None",
                    "reply_entity_name":"None",
                    "reply_service_name":"None",
                    "service_name":service_name,
                    "entity_name":entity_name,
                    "body":json.dumps(inventory_toupdate)

                }
            )


        try:
            invoice_no = getattr(data, 'invoice_no', None) or str(data.id)
            from messaging.main import RabbitMQMessagingConfig
            rabbitmq_msg_obj = RabbitMQMessagingConfig()

            def _is_empty_or_none(val):
                if val is None: return True
                if isinstance(val, (dict, list, set, str, tuple)) and len(val) == 0: return True
                return str(val).strip() in ("None", "{}", "[]", "", "null", "NoneType")

            dumped_updates = data.model_dump(exclude_unset=True, exclude_none=True)
            changes = []
            for key, new_val in dumped_updates.items():
                if key in ["id", "shop_id", "user_id", "cur_user_id"]:
                    continue
                prev_val = existing_read_doc_initial.get(key) if existing_read_doc_initial and isinstance(existing_read_doc_initial, dict) else None
                if _is_empty_or_none(prev_val) and _is_empty_or_none(new_val):
                    continue
                if prev_val != new_val and str(prev_val).strip() != str(new_val).strip():
                    changes.append({
                        "field": key,
                        "before": str(prev_val) if prev_val is not None else "None",
                        "after": str(new_val) if new_val is not None else "None"
                    })

            effective_ui_id = getattr(fresh_pur, 'ui_id', None) or getattr(data, 'ui_id', None) or str(data.id)
            await rabbitmq_msg_obj.publish_event(
                routing_key="activity_logs.routing.key",
                exchange_name="activity_logs.exchange",
                payload={
                    "shop_id": data.shop_id,
                    **get_activity_log_user_info(),
                    "service": "Purchase",
                    "action": "UPDATED",
                    "entity_type": "PURCHASE",
                    "entity_id": str(effective_ui_id),
                    "entity_name": str(invoice_no),
                    "description": f"Updated Purchase {invoice_no} ({effective_ui_id})",
                    "changes": changes
                },
                headers={}
            )
        except Exception as e:
            ic(f"Failed to publish activity log: {e}")

        return True

    async def delete(self, data: DeletePurchaseSchema):
        from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo, PurchaseStatsReadDbRepo, SupplierStatsReadDbRepo
        from schemas.v1.purchase_schemas.db_schemas import DeletePurchaseDbSchema
        import asyncio

        shop_id = data.shop_id
        purchase_id = data.id

        # 1. Delete from Mongo Read DB
        mongo_deleted = await PurchaseReadDbRepo.delete_purchase(purchase_id)

        # 2. Delete from Postgres Primary DB
        final_data = DeletePurchaseDbSchema(id=purchase_id, shop_id=shop_id)
        pg_res = await self.purchase_repo_obj.delete_purchase(data=final_data)

        # 3. Trigger stats update
        try:
            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))
        except Exception:
            pass

        if mongo_deleted or pg_res:
            try:
                invoice_no = str(data.id)
                from messaging.main import RabbitMQMessagingConfig
                rabbitmq_msg_obj = RabbitMQMessagingConfig()
                await rabbitmq_msg_obj.publish_event(
                    routing_key="activity_logs.routing.key",
                    exchange_name="activity_logs.exchange",
                    payload={
                        "shop_id": data.shop_id,
                        **get_activity_log_user_info(),
                        "service": "Purchase",
                        "action": "DELETED",
                        "entity_type": "PURCHASE",
                        "entity_id": str(data.id),
                        "entity_name": str(invoice_no),
                        "description": f"Deleted Purchase ({data.id})",
                        "changes": []
                    },
                    headers={}
                )
            except Exception as e:
                ic(f"Failed to publish activity log: {e}")

        return True

    async def bulk_delete(self, shop_id: str, ids: List[str]) -> dict:
        """Bulk delete purchases belonging to shop_id across Postgres and Mongo Read DB."""
        from infras.read_db.repos.purchase_repo import (
            PurchaseReadDbRepo,
            PurchaseStatsReadDbRepo,
            SupplierStatsReadDbRepo,
        )

        deleted_ids: List[str] = []
        failed_items: List[dict] = []
        affected_supplier_ids = set()

        seen = set()
        clean_ids: List[str] = []
        for raw_id in ids or []:
            pid = str(raw_id).strip()
            if pid and pid not in seen:
                seen.add(pid)
                clean_ids.append(pid)

        for pid in clean_ids:
            try:
                pg_row = await self.purchase_repo_obj.delete_for_bulk(shop_id=shop_id, identifier=pid)
                candidate_ids = [pid]
                if pg_row:
                    if pg_row.get("id"):
                        candidate_ids.append(str(pg_row["id"]))
                    if pg_row.get("ui_id"):
                        candidate_ids.append(str(pg_row["ui_id"]))
                    if pg_row.get("supplier_id"):
                        affected_supplier_ids.add(str(pg_row["supplier_id"]))

                mongo_deleted = False
                mongo_suppliers: List[str] = []
                try:
                    mongo_deleted, mongo_suppliers = await PurchaseReadDbRepo.delete_purchase_for_shop(
                        purchase_ids=candidate_ids,
                        shop_id=shop_id,
                    )
                    for sup_id in mongo_suppliers:
                        affected_supplier_ids.add(sup_id)
                except Exception as me:
                    ic(f"Error deleting purchase {pid} from Read DB: {me}")

                if pg_row or mongo_deleted:
                    deleted_ids.append(pid)
                else:
                    failed_items.append({"id": pid, "reason": "Purchase not found in shop"})
            except Exception as e:
                ic(f"Error bulk deleting purchase {pid}: {e}")
                failed_items.append({"id": pid, "reason": str(e)})

        deleted_count = len(deleted_ids)
        if deleted_count > 0:
            await self.session.commit()

            try:
                await PurchaseStatsReadDbRepo.update_stats(shop_id)
                for sup_id in affected_supplier_ids:
                    await SupplierStatsReadDbRepo.update_supplier_stats(shop_id, sup_id)
            except Exception as e:
                ic(f"Failed to update purchase stats during bulk delete: {e}")

            try:
                from messaging.main import RabbitMQMessagingConfig
                rabbitmq_msg_obj = RabbitMQMessagingConfig()
                await rabbitmq_msg_obj.publish_event(
                    routing_key="activity_logs.routing.key",
                    exchange_name="activity_logs.exchange",
                    payload={
                        "shop_id": shop_id,
                        **get_activity_log_user_info(),
                        "service": "Purchase",
                        "action": "DELETED",
                        "entity_type": "PURCHASES",
                        "entity_id": "BULK_DELETE",
                        "entity_name": f"{deleted_count} Purchases",
                        "description": f"{deleted_count} Purchases deleted",
                        "changes": [],
                    },
                    headers={},
                )
            except Exception as e:
                ic(f"Failed to publish bulk delete activity log for purchases: {e}")

        return {
            "deleted_count": deleted_count,
            "failed_count": len(failed_items),
            "total": len(clean_ids),
            "deleted_ids": deleted_ids,
            "failed_items": failed_items,
        }


    async def get_purchases(self,data:GetAllPurchaseSchemas):
        return await self.purchase_repo_obj.get_purchases(data=data)

    async def get_purchase_by_id(self,data:GetPurchaseByIdSchema):
        return await self.purchase_repo_obj.get_purchase_by_id(data=data)
    
    async def get_purchase_by_shop_id(self,data:GetPurchaseByShopIdSchema):
        return await self.purchase_repo_obj.get_purchase_by_shop_id(data=data)
    
    async def get_history(self, purchase_id: str):
        return await self.purchase_repo_obj.get_history_by_purchase_id(purchase_id=purchase_id)

    async def cancel(self, data: CancelPurchaseSchema, executing_user_id: Optional[str] = None) -> dict:
        from sqlalchemy import update
        from fastapi import HTTPException
        from hyperlocal_platform.core.models.req_res_models import ErrorResponseTypDict
        from infras.read_db.main import PURCHAESE_COLLECTION, MONGO_CLIENT
        import asyncio
        from infras.read_db.repos.purchase_repo import SupplierStatsReadDbRepo, PurchaseStatsReadDbRepo

        shop_id = data.shop_id
        purchase_id = data.id

        pur_db_res = await self.purchase_repo_obj.get_purchase_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))
        read_doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))

        if not pur_db_res and not read_doc:
            raise HTTPException(
                status_code=404,
                detail=ErrorResponseTypDict(
                    msg="Error : Canceling Purchase",
                    status_code=404,
                    description=f"Purchase with ID '{purchase_id}' not found.",
                    success=False
                )
            )

        current_status = getattr(pur_db_res, 'status', None) or (read_doc.get("status") if read_doc else None)
        if current_status and str(current_status).upper() == "CANCELED":
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Canceling Purchase",
                    status_code=400,
                    description="Purchase is already canceled.",
                    success=False
                )
            )

        # Check if purchase has any existing returns
        from sqlalchemy import select, func
        from infras.primary_db.models.purchase_model import PurchaseReturns

        stmt_ret = select(func.count(PurchaseReturns.id)).where(PurchaseReturns.purchase_id == purchase_id)
        res_ret = await self.session.execute(stmt_ret)
        pg_returns_count = res_ret.scalar() or 0

        has_mongo_returns = bool(read_doc and read_doc.get("returns") and len(read_doc.get("returns")) > 0)
        has_returned_items = False
        if read_doc and read_doc.get("items"):
            for itm in read_doc["items"]:
                if isinstance(itm, dict) and (float(itm.get("returned_quantity") or 0) > 0 or (itm.get("returns") and len(itm.get("returns")) > 0)):
                    has_returned_items = True
                    break

        if pg_returns_count > 0 or has_mongo_returns or has_returned_items:
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Canceling Purchase",
                    status_code=400,
                    description="Cannot cancel purchase because it has existing purchase returns.",
                    success=False
                )
            )


        invoice_no = getattr(pur_db_res, 'invoice_no', None) or (read_doc.get("invoice_no") if read_doc else purchase_id)
        pur_ui_id = getattr(pur_db_res, 'ui_id', None) or (read_doc.get("ui_id") if read_doc else None) or invoice_no or purchase_id
        pur_name = f"{invoice_no} ({pur_ui_id})" if (invoice_no and pur_ui_id and invoice_no != pur_ui_id) else (invoice_no or pur_ui_id)

        # Handle DRAFT status
        if current_status and str(current_status).upper() == "DRAFT":
            stmt = (
                update(Purchase)
                .where(Purchase.id == purchase_id, Purchase.shop_id == shop_id)
                .values(status="CANCELED")
            )
            await self.session.execute(stmt)

            await PURCHAESE_COLLECTION.update_many(
                {"$or": [{"purchase_id": purchase_id}, {"id": purchase_id}], "shop_id": shop_id},
                {"$set": {"status": "CANCELED", "payment_status": "CANCELED", "outstanding_amount": 0.0, "can_update": False}}
            )

            await _send_activity_log(
                shop_id=shop_id,
                action="CANCELED",
                entity_id=str(pur_ui_id),
                description=f"Canceled Draft Purchase {pur_name}",
                entity_name=str(invoice_no)
            )

            return {
                "success": True,
                "id": purchase_id,
                "status": "CANCELED",
                "payment_status": "CANCELED",
                "msg": "Draft purchase canceled successfully"
            }

        # Handle COMPLETED / active purchase
        raw_items = pur_db_res.items if (pur_db_res and pur_db_res.items) else (read_doc.get("items") or [])
        read_items_map = {itm.get("id"): itm for itm in (read_doc.get("items") or []) if isinstance(itm, dict) and itm.get("id")}

        product_ids = set()
        items_to_process = []

        for item in raw_items:
            if isinstance(item, dict):
                p_id = item.get("product_id")
                item_id = item.get("id")
                v_id = item.get("variant_id") or (item.get("variant_infos", {}).get("id") if isinstance(item.get("variant_infos"), dict) else None)
                b_id = item.get("batch_id") or (item.get("batch_infos", {}).get("id") if isinstance(item.get("batch_infos"), dict) else None)
                stocks_info_dict = item.get("stocks_infos") or item.get("stock_infos") or {}
                purchased_qty = float(stocks_info_dict.get("stocks") if isinstance(stocks_info_dict, dict) and stocks_info_dict.get("stocks") is not None else (item.get("stocks") or item.get("quantity") or 0.0))
                serials = item.get("serial_numbers") or item.get("serialno_numbers") or item.get("serialno_infos") or []
                item_name = item.get("name") or p_id
                returned_qty = float(item.get("returned_quantity") or 0.0)
                buy_price = float(item.get("buy_price") or (item.get("pricing_infos", {}).get("buy_price") if isinstance(item.get("pricing_infos"), dict) else 0.0))
            else:
                p_id = item.product_id
                item_id = item.id
                v_id = item.variant_id
                b_id = item.batch_id
                purchased_qty = float(item.stocks or 0.0)
                serials = item.serial_numbers or []
                item_name = p_id
                read_item_doc = read_items_map.get(item_id) or {}
                returned_qty = float(read_item_doc.get("returned_quantity") or 0.0)
                if read_item_doc.get("name"):
                    item_name = read_item_doc.get("name")
                buy_price = float(item.pricing_infos[0].buy_price if item.pricing_infos else (read_item_doc.get("buy_price") or 0.0))

            if p_id:
                product_ids.add(p_id)
                items_to_process.append({
                    "item_id": item_id,
                    "product_id": p_id,
                    "variant_id": v_id,
                    "batch_id": b_id,
                    "purchased_qty": purchased_qty,
                    "returned_qty": returned_qty,
                    "qty_to_revert": max(0.0, purchased_qty - returned_qty),
                    "serials": serials,
                    "name": item_name,
                    "buy_price": buy_price
                })

        prod_inv_collection = MONGO_CLIENT["InventoryServiceReadDb"]["ProdInvCollections"]
        cursor = prod_inv_collection.find({"id": {"$in": list(product_ids)}, "shop_id": shop_id})
        product_docs = {doc["id"]: doc async for doc in cursor}

        # Check physical and available stock availability for ALL items before making changes
        for proc_item in items_to_process:
            qty_to_revert = proc_item["qty_to_revert"]
            if qty_to_revert <= 0:
                continue

            p_id = proc_item["product_id"]
            v_id = proc_item["variant_id"]
            b_id = proc_item["batch_id"]
            item_name = proc_item["name"]
            purchased_qty = proc_item["purchased_qty"]

            prod_doc = product_docs.get(p_id) or {}
            type_infos = prod_doc.get("type_infos") or {}
            has_batch = type_infos.get("has_batch") if type_infos and "has_batch" in type_infos else prod_doc.get("has_batch", False)
            has_variant = type_infos.get("has_variant") if type_infos and "has_variant" in type_infos else prod_doc.get("has_variant", False)

            target_stock_infos = {}
            if prod_doc.get("inventory_units") and isinstance(prod_doc.get("inventory_units"), list):
                for unit in prod_doc["inventory_units"]:
                    if not isinstance(unit, dict):
                        continue
                    u_v_id = (unit.get("variant_infos") or {}).get("id") if isinstance(unit.get("variant_infos"), dict) else None
                    u_b_id = (unit.get("batch_infos") or {}).get("id") if isinstance(unit.get("batch_infos"), dict) else None
                    
                    if v_id and b_id:
                        if u_v_id == v_id and u_b_id == b_id:
                            target_stock_infos = unit.get("stock_infos") or unit.get("stocks_infos") or {}
                            break
                    elif v_id:
                        if u_v_id == v_id:
                            target_stock_infos = unit.get("stock_infos") or unit.get("stocks_infos") or {}
                            break
                    elif b_id:
                        if u_b_id == b_id:
                            target_stock_infos = unit.get("stock_infos") or unit.get("stocks_infos") or {}
                            break
                    else:
                        target_stock_infos = unit.get("stock_infos") or unit.get("stocks_infos") or {}
                        break

            if not target_stock_infos:
                if has_variant and v_id:
                    variants = prod_doc.get("variants") or {}
                    variant_data = {}
                    if isinstance(variants, dict):
                        variant_data = variants.get(v_id) or {}
                    elif isinstance(variants, list):
                        variant_data = next((v for v in variants if isinstance(v, dict) and v.get("id") == v_id), {})
                    
                    if has_batch and b_id:
                        batches = variant_data.get("batch_infos") or []
                        matched_b = next((b for b in batches if isinstance(b, dict) and (b.get("id") == b_id or b.get("name") == b_id)), {})
                        target_stock_infos = matched_b.get("stock_infos") or matched_b.get("stocks_infos") or {}
                    else:
                        target_stock_infos = variant_data.get("stock_infos") or variant_data.get("stocks_infos") or {}
                elif has_batch and b_id:
                    batches = prod_doc.get("batch_infos") or []
                    matched_b = next((b for b in batches if isinstance(b, dict) and (b.get("id") == b_id or b.get("name") == b_id)), {})
                    target_stock_infos = matched_b.get("stock_infos") or matched_b.get("stocks_infos") or {}
                else:
                    target_stock_infos = prod_doc.get("stock_infos") or prod_doc.get("stocks_infos") or {}

            physical_stock = float(
                target_stock_infos.get("physical_stocks")
                if target_stock_infos.get("physical_stocks") is not None
                else (target_stock_infos.get("physical_Stocks") if target_stock_infos.get("physical_Stocks") is not None else (target_stock_infos.get("stocks") if target_stock_infos.get("stocks") is not None else (prod_doc.get("stocks") or 0.0)))
            )
            available_stock = float(
                target_stock_infos.get("available_stocks")
                if target_stock_infos.get("available_stocks") is not None
                else (target_stock_infos.get("available_Stocks") if target_stock_infos.get("available_Stocks") is not None else physical_stock)
            )

            current_stock = min(physical_stock, available_stock)

            if current_stock < qty_to_revert:
                raise HTTPException(
                    status_code=400,
                    detail=ErrorResponseTypDict(
                        msg="Error : Canceling Purchase",
                        status_code=400,
                        description=f"Cannot cancel purchase because current available stock for product '{item_name}' ({current_stock}) is less than the purchased quantity ({qty_to_revert}). Available stock must be greater than or equal to {qty_to_revert} to cancel.",
                        success=False
                    )
                )

        # Revert stocks and process cancellation
        inventory_toupdate = []
        for proc_item in items_to_process:
            qty_to_revert = proc_item["qty_to_revert"]
            if qty_to_revert <= 0:
                continue

            p_id = proc_item["product_id"]
            v_id = proc_item["variant_id"]
            b_id = proc_item["batch_id"]
            serials = proc_item["serials"]

            normalized_serials = normalize_serial_numbers(serials)

            pur_ui_id = getattr(pur_db_res, 'ui_id', None) or (read_doc.get("ui_id") if read_doc else None) or invoice_no or purchase_id
            u_ctx = current_user_ctx.get() or {}
            u_name = u_ctx.get("name") or u_ctx.get("user_name") or ""
            u_email = u_ctx.get("email") or ""
            added_by_str = u_name or u_email or "System"
            if u_name and u_email and f"- {u_email}" not in added_by_str:
                added_by_str = f"{u_name} - {u_email}"

            inventory_toupdate.append({
                "shop_id": shop_id,
                "product_id": p_id,
                "variant_id": v_id,
                "batch_infos": {"id": b_id} if b_id else None,
                "serialno_infos": normalized_serials,
                "stocks": qty_to_revert,
                "type": "DECREMENT",
                "entity_name": "PURCHASE_CANCEL",
                "entity_id": str(pur_ui_id),
                "ui_id": str(pur_ui_id),
                "purchase_ui_id": str(pur_ui_id),
                "purchase_id": str(pur_ui_id),
                "buy_price": proc_item.get("buy_price", 0.0),
                "create_stock_mov_adj": True,
                "user_infos": u_ctx,
                "user_info": u_ctx,
                "added_by": added_by_str
            })

            # Update local Mongo ProdInvCollections stock directly
            prod_doc = product_docs.get(p_id)
            if prod_doc:
                type_infos = prod_doc.get("type_infos") or {}
                has_batch = type_infos.get("has_batch") if type_infos and "has_batch" in type_infos else prod_doc.get("has_batch", False)
                has_variant = type_infos.get("has_variant") if type_infos and "has_variant" in type_infos else prod_doc.get("has_variant", False)

                try:
                    if has_variant and v_id:
                        if has_batch and b_id:
                            await prod_inv_collection.update_one(
                                {"id": p_id, "shop_id": shop_id},
                                {"$inc": {"variants.$[v].batch_infos.$[b].stock_infos.physical_stocks": -qty_to_revert}},
                                array_filters=[{"v.id": v_id}, {"b.id": b_id}]
                            )
                        else:
                            await prod_inv_collection.update_one(
                                {"id": p_id, "shop_id": shop_id},
                                {"$inc": {"variants.$[v].stock_infos.physical_stocks": -qty_to_revert}},
                                array_filters=[{"v.id": v_id}]
                            )
                    elif has_batch and b_id:
                        await prod_inv_collection.update_one(
                            {"id": p_id, "shop_id": shop_id},
                            {"$inc": {"batch_infos.$[b].stock_infos.physical_stocks": -qty_to_revert}},
                            array_filters=[{"b.id": b_id}]
                        )
                    else:
                        await prod_inv_collection.update_one(
                            {"id": p_id, "shop_id": shop_id},
                            {"$inc": {"stock_infos.physical_stocks": -qty_to_revert}}
                        )
                except Exception as ex:
                    ic(f"Error updating mongo physical_stocks directly on cancel: {ex}")

        # Update Postgres status
        supplier_id = (getattr(pur_db_res, 'supplier_id', None) if pur_db_res else None) or (read_doc.get("supplier_id") if read_doc else None) or (read_doc.get("supplier", {}).get("supplier_id") if isinstance(read_doc.get("supplier"), dict) else None)
        outstanding_amount = float(read_doc.get("outstanding_amount", 0.0)) if read_doc else 0.0

        stmt = (
            update(Purchase)
            .where(Purchase.id == purchase_id, Purchase.shop_id == shop_id)
            .values(status="CANCELED")
        )
        await self.session.execute(stmt)
        await self.session.commit()

        # Update Read DB Mongo status
        await PURCHAESE_COLLECTION.update_many(
            {"$or": [{"purchase_id": purchase_id}, {"id": purchase_id}], "shop_id": shop_id},
            {"$set": {"status": "CANCELED", "payment_status": "CANCELED", "outstanding_amount": 0.0, "can_update": False}}
        )

        if supplier_id:
            try:
                from messaging.main import RabbitMQMessagingConfig
                rabbitmq_msg_obj = RabbitMQMessagingConfig()
                rev_outstanding = float(max(0.0, outstanding_amount))
                item_infos_doc = (read_doc.get("item_infos") or {}) if read_doc else {}
                if not item_infos_doc and pur_db_res and getattr(pur_db_res, "item_infos", None):
                    item_infos_doc = pur_db_res.item_infos if isinstance(pur_db_res.item_infos, dict) else {}
                charges_doc = (read_doc.get("charges_infos") or {}) if read_doc else (getattr(pur_db_res, "charges_infos", None) or {})
                calc_doc = (read_doc.get("calculations") or read_doc.get("calculation_infos") or {}) if read_doc else (getattr(pur_db_res, "calculation_infos", None) or {})

                if read_doc and read_doc.get("total_cost") is not None and float(read_doc.get("total_cost") or 0.0) > 0:
                    total_amount = float(read_doc.get("total_cost") or 0.0)
                elif read_doc and read_doc.get("total_amount") is not None and float(read_doc.get("total_amount") or 0.0) > 0:
                    total_amount = float(read_doc.get("total_amount") or 0.0)
                elif item_infos_doc.get("total_pur_cost") is not None:
                    base_cost = float(item_infos_doc.get("total_pur_cost") or 0.0)
                    gst_cost = float(item_infos_doc.get("total_gst_amount") or 0.0)
                    distribute_by = str(calc_doc.get("distribute_by", "NONE") if isinstance(calc_doc, dict) else "NONE").upper()
                    transport_ch = float(charges_doc.get("transport_charge", 0) or 0) if isinstance(charges_doc, dict) else 0.0
                    other_ch = float(charges_doc.get("other_charge", 0) or 0) if isinstance(charges_doc, dict) else 0.0
                    extra_charges = (transport_ch + other_ch) if distribute_by == "NONE" else 0.0
                    total_amount = round(base_cost + gst_cost + extra_charges, 2)
                elif read_doc:
                    total_amount = float(read_doc.get("paid_amount") or 0.0) + rev_outstanding
                else:
                    total_amount = sum(p["qty_to_revert"] * p["buy_price"] for p in items_to_process)

                supplier_payload = {
                    "id": supplier_id,
                    "shop_id": shop_id,
                    "outstanding_infos": {
                        "amount": rev_outstanding
                    },
                    "type": "DECREMENT",
                    "entity_name": "purchase",
                    "entity_id": purchase_id,
                    "invoice_no": invoice_no,
                    "payment_method": "ADJUSTED",
                    "cleared_amount": 0.0,
                    "outstanding_amount": 0.0,
                    "notes": f"Cancelled purchase {invoice_no} (Total: ₹{float(total_amount):.2f}, Outstanding reversed: ₹{rev_outstanding:.2f})",
                    "from_purchase_service": True
                }
                await rabbitmq_msg_obj.publish_event(
                    routing_key="suppliers.service.routing.key",
                    exchange_name="suppliers.service.exchange",
                    payload=supplier_payload,
                    headers={
                        "entity_name": "update_supllier_outstanding",
                        "service_name": "SUPPLIERS",
                        "saga_id": "none",
                        "reply_key": "none",
                        "reply_exchange": "none",
                        "reply_entity_name": "none",
                        "body": supplier_payload
                    }
                )
            except Exception as e:
                ic(f"Failed to publish supplier outstanding decrement on cancel: {e}")

        # Recalculate supplier stats and purchase stats in Mongo
        if supplier_id:
            asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id))
        asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))

        # Send Analytics Reversal Event
        try:
            from messaging.main import RabbitMQMessagingConfig
            rabbitmq_msg_obj = RabbitMQMessagingConfig()

            analytics_datas = []
            for i, proc_item in enumerate(items_to_process):
                qty_reverted = proc_item["qty_to_revert"]
                b_price = proc_item["buy_price"]
                item_amount = qty_reverted * b_price
                item_outstanding_delta = outstanding_amount if i == 0 else 0.0

                analytics_datas.append({
                    "purchase_id": purchase_id,
                    "supplier_id": supplier_id,
                    "product_id": proc_item["product_id"],
                    "variant_id": proc_item["variant_id"],
                    "batch_id": proc_item["batch_id"],
                    "stocks": -qty_reverted,
                    "purchase_amounts": -item_amount,
                    "gross_spend": -float(locals().get("total_amount", item_amount) if i == 0 else 0.0),
                    "outstanding_amounts": -item_outstanding_delta
                })

            analytics_payload = {
                "shop_id": shop_id,
                "total_purchase": -1,
                "datas": analytics_datas
            }

            await rabbitmq_msg_obj.publish_event(
                routing_key="analytics.service.routing.key",
                exchange_name="analytics.service.exchange",
                payload=analytics_payload,
                headers={
                    "entity_name": "purchase_event",
                    "service_name": "ANALYTICS",
                    "saga_id": "none",
                    "reply_key": "none",
                    "reply_exchange": "none",
                    "reply_entity_name": "none",
                    "body": analytics_payload
                }
            )
        except Exception as e:
            ic(f"Failed to publish analytics cancel event: {e}")

        # Emit Saga for product inventory update
        if inventory_toupdate:
            routing_key = "products.service.routing.key"
            exchange_name = "products.service.exchange"
            entity_name = "update_bulk_prodinv"
            service_name = "PRODUCTS"

            saga_id: str = generate_uuid()
            steps = {
                "PRODUCT_VERIFY_UPDATE": SagaStepsValueEnum.PENDING
            }

            saga_data = {"purchase": {"id": purchase_id, "shop_id": shop_id, "status": "CANCELED"}}
            try:
                await SagaProducer.emit(
                    saga_payload=CreateSagaStateSchema(
                        id=saga_id,
                        status=SagaStatusEnum.IN_PROGRESS,
                        type="PURCHASE_CANCELED",
                        steps=steps,
                        execution=SagaStateExecutionTypDict(
                            step="PRODUCT_VERIFY_UPDATE",
                            service=service_name
                        ),
                        data=saga_data
                    ),
                    routing_key=routing_key,
                    exchange_name=exchange_name,
                    headers={
                        "reply_key": "None",
                        "reply_exchange": "None",
                        "reply_entity_name": "None",
                        "reply_service_name": "None",
                        "service_name": service_name,
                        "entity_name": entity_name,
                        "body": json.dumps(inventory_toupdate)
                    }
                )
            except Exception as e:
                ic(f"Failed to emit PURCHASE_CANCELED saga: {e}")

        # Send Activity Log
        await _send_activity_log(
            shop_id=shop_id,
            action="CANCELED",
            entity_id=str(pur_ui_id),
            description=f"Canceled Purchase {pur_name}",
            entity_name=str(invoice_no)
        )

        return {
            "success": True,
            "id": purchase_id,
            "status": "CANCELED",
            "payment_status": "CANCELED",
            "msg": "Purchase canceled successfully"
        }


    
                    
            


        
        

            

            




        

    
    

    async def record_payment(self, data: RecordPurchasePaymentSchema) -> dict:
        purchase_id = data.purchase_id or data.id
        shop_id = data.shop_id
        if not purchase_id or not shop_id:
            return {"success": False, "msg": "Missing purchase_id or shop_id"}
        
        # 1. Fetch current purchase from Read DB and/or PG
        read_doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))
        
        from ..models.purchase_model import Purchase
        from sqlalchemy import select, update, or_
        stmt = select(Purchase).where(
            Purchase.shop_id == shop_id,
            or_(
                Purchase.id == purchase_id,
                Purchase.ui_id == purchase_id,
                Purchase.invoice_no == purchase_id
            )
        )
        pg_res = (await self.session.execute(stmt)).scalars().first()
        
        if not read_doc and not pg_res:
            return {"success": False, "msg": f"Purchase '{purchase_id}' not found"}
        
        canonical_purchase_id = (pg_res.id if pg_res else None) or (read_doc.get("purchase_id") if read_doc else None) or (read_doc.get("id") if read_doc else None) or purchase_id
        supplier_id = (read_doc.get("supplier", {}).get("supplier_id") if read_doc and isinstance(read_doc.get("supplier"), dict) else None) or (getattr(pg_res, "supplier_id", None) if pg_res else None) or data.supplier_id
        invoice_no = (read_doc.get("invoice_no") if read_doc else None) or (getattr(pg_res, "invoice_no", None) if pg_res else None) or (read_doc.get("ui_id") if read_doc else None) or (getattr(pg_res, "ui_id", None) if pg_res else None) or data.invoice_no or ""
        pur_ui_id = (read_doc.get("ui_id") if read_doc else None) or (getattr(pg_res, "ui_id", None) if pg_res else None) or invoice_no or purchase_id
        
        # 2. Get current payment list
        current_payments = []
        if read_doc and read_doc.get("payment_infos"):
            current_payments = list(read_doc.get("payment_infos"))
        elif pg_res and pg_res.payment_infos:
            current_payments = list(pg_res.payment_infos)
        
        # 3. Build new payment record
        pay_method = (data.payment_method or "CASH").upper()
        amount_val = float(data.amount)
        if amount_val <= 0:
            return {"success": False, "msg": "Payment amount must be greater than 0"}
        
        import datetime
        pay_date = data.date
        if not pay_date:
            pay_date = datetime.datetime.utcnow().isoformat()
        elif isinstance(pay_date, (datetime.datetime, datetime.date)):
            pay_date = pay_date.isoformat()
        
        new_pay_entry = {
            "method": pay_method,
            "amount": amount_val,
            "date": str(pay_date)
        }
        if data.reference_no:
            new_pay_entry["reference_no"] = str(data.reference_no).strip()
        if data.notes:
            new_pay_entry["notes"] = str(data.notes).strip()
        
        # Calculate total amounts and current outstanding before applying payment
        item_infos = (read_doc.get("item_infos") if read_doc else {}) or (pg_res.item_infos if pg_res else {}) or {}
        calc_dict = (read_doc.get("calculations") if read_doc else {}) or (pg_res.calculation_infos if pg_res else {}) or {}
        
        calc_total = float(calc_dict.get("total_amount", 0) or calc_dict.get("grand_total", 0) or 0)
        doc_total = float(read_doc.get("total_amount", 0) or read_doc.get("amount", 0) or 0) if read_doc else 0.0
        items_total = float(item_infos.get("total_pur_cost", 0) + item_infos.get("total_gst_amount", 0))
        total_pur_cost = calc_total or doc_total or items_total

        current_amount_paid = sum(float(p.get("amount", 0)) for p in current_payments)
        
        recorded_outstanding = None
        if read_doc and read_doc.get("outstanding_amount") is not None:
            try:
                recorded_outstanding = float(read_doc.get("outstanding_amount"))
            except Exception:
                pass
        
        computed_outstanding = max(0.0, round(total_pur_cost - current_amount_paid, 2))
        current_outstanding = recorded_outstanding if recorded_outstanding is not None else computed_outstanding

        if current_outstanding <= 0:
            from fastapi import HTTPException
            raise HTTPException(
                status_code=400,
                detail=f"Purchase ({invoice_no or purchase_id}) has already been fully paid with ₹0 outstanding."
            )

        if amount_val > current_outstanding + 0.01:
            from fastapi import HTTPException
            raise HTTPException(
                status_code=400,
                detail=f"Payment amount (₹{amount_val:,.2f}) cannot exceed purchase outstanding balance (₹{current_outstanding:,.2f})"
            )

        updated_payments = list(current_payments) + [new_pay_entry]
        total_amount_paid = current_amount_paid + amount_val
        outstanding_amount = max(0.0, round(total_pur_cost - total_amount_paid, 2))
        
        if outstanding_amount == 0:
            outstanding_status = "COMPLETED"
        elif total_amount_paid == 0:
            outstanding_status = "NOT-PAID"
        else:
            outstanding_status = "PARTIALY-PAID"
            
        # 5. Update PG without incrementing update_count
        if pg_res:
            stmt_update = (
                update(Purchase)
                .where(Purchase.id == canonical_purchase_id, Purchase.shop_id == shop_id)
                .values(
                    payment_infos=updated_payments
                )
            )
            await self.session.execute(stmt_update)
            await self.session.commit()
            
        # 6. Update MongoDB Read DB
        from infras.read_db.main import PURCHAESE_COLLECTION
        from infras.read_db.repos.purchase_repo import PurchaseStatsReadDbRepo, SupplierStatsReadDbRepo
        await PURCHAESE_COLLECTION.update_one(
            {"$or": [{"purchase_id": canonical_purchase_id}, {"id": canonical_purchase_id}], "shop_id": shop_id},
            {"$set": {
                "payment_infos": updated_payments,
                "paid_amount": total_amount_paid,
                "outstanding_amount": outstanding_amount,
                "payment_status": outstanding_status,
                "updated_at": datetime.datetime.utcnow()
            }}
        )
        import asyncio
        asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))
        if supplier_id:
            asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id))
            
        # 7. Sync with Supplier Service if not originated from Supplier Service
        if not data.from_supplier_service and supplier_id:
            try:
                import os, httpx
                supplier_service_url = os.getenv("SUPPLIER_SERVICE_URL", "http://127.0.0.1:8002")
                async with httpx.AsyncClient(timeout=5.0) as client:
                    ref_suffix = f" (Txn/Ref: {data.reference_no})" if getattr(data, "reference_no", None) else ""
                    notes_str = data.notes or f"Payment recorded for purchase {invoice_no}"
                    if ref_suffix and ref_suffix not in notes_str:
                        notes_str += ref_suffix

                    await client.put(
                        f"{supplier_service_url}/suppliers/outstanding",
                        json={
                            "id": supplier_id,
                            "shop_id": shop_id,
                            "outstanding_infos": {"amount": amount_val},
                            "type": "DECREMENT",
                            "entity_name": "PURCHASE",
                            "entity_id": purchase_id,
                            "invoice_no": invoice_no,
                            "payment_method": pay_method,
                            "notes": notes_str,
                            "cleared_amount": amount_val,
                            "outstanding_amount": outstanding_amount,
                            "from_purchase_service": True
                        }
                    )
            except Exception as e:
                ic(f"Failed to sync payment to supplier service: {e}")
                
        # 8. Publish analytics event
        try:
            from messaging.main import RabbitMQMessagingConfig
            rabbitmq_msg_obj = RabbitMQMessagingConfig()
            analytics_payload = {
                "shop_id": shop_id,
                "entity_name": "PURCHASE",
                "entity_id": str(purchase_id),
                "action": "UPDATE"
            }
            await rabbitmq_msg_obj.publish_event(
                routing_key="analytics.service.routing.key",
                exchange_name="analytics.service.exchange",
                payload=analytics_payload,
                headers={
                    "entity_name": "purchase_event",
                    "service_name": "ANALYTICS",
                    "saga_id": "none",
                    "reply_key": "none",
                    "reply_exchange": "none",
                    "reply_entity_name": "none",
                    "body": analytics_payload
                }
            )
            if supplier_id:
                supp_analytics_payload = {
                    "shop_id": shop_id,
                    "entity_name": "SUPPLIER",
                    "entity_id": str(supplier_id),
                    "action": "UPDATE"
                }
                await rabbitmq_msg_obj.publish_event(
                    routing_key="analytics.service.routing.key",
                    exchange_name="analytics.service.exchange",
                    payload=supp_analytics_payload,
                    headers={
                        "entity_name": "supplier_event",
                        "service_name": "ANALYTICS",
                        "saga_id": "none",
                        "reply_key": "none",
                        "reply_exchange": "none",
                        "reply_entity_name": "none",
                        "body": supp_analytics_payload
                    }
                )
        except Exception as e:
            ic(f"Failed to publish analytics event on purchase payment: {e}")

        # 9. Activity log
        try:
            pur_name = f"{invoice_no} ({pur_ui_id})" if (invoice_no and pur_ui_id and invoice_no != pur_ui_id) else (invoice_no or pur_ui_id)
            await _send_activity_log(
                shop_id=shop_id,
                action="PAYMENT_RECORDED",
                entity_id=str(pur_ui_id),
                description=f"Recorded payment of {amount_val} ({pay_method}) for Purchase {pur_name}",
                entity_name=str(invoice_no)
            )
        except Exception as e:
            ic(f"Failed to record activity log on purchase payment: {e}")
        
        return {
            "success": True,
            "id": purchase_id,
            "paid_amount": total_amount_paid,
            "outstanding_amount": outstanding_amount,
            "payment_status": outstanding_status,
            "msg": "Payment recorded successfully"
        }
