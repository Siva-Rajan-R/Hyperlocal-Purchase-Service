from models.repo_models.base_repo_model import BaseRepoModel
from models.service_models.base_service_model import BaseServiceModel
from sqlalchemy import select,update,delete,func,or_,and_,String,case,literal,literal_column,bindparam,exists,not_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload,load_only
from ..models.purchase_model import Purchase,PurchaseItems,PurchaseItemsPricing,PurchaseItemsStoragelocation,PurchaseItemsReorderPoint,PurchaseReturns
from schemas.v1.purchase_schemas.db_schemas import CreatePurchaseDbSchema,CreatePurchaseItemsDbSchema,UpdatePurchaseDbSchema,UpdatePurchaseItemsDbSchema,DeletePurchaseDbSchema,CreatePurchasePricingDbSchema,CreateStorageLocationDbSchema,UpdatePurchasePricingDbSchema,UpdateStorageLocationDbSchema,UpdateReorderPointDbSchema,CreateReorderPointDbSchema
from schemas.v1.purchase_schemas.request_schema import GetAllPurchaseSchemas,GetPurchaseByIdSchema,GetPurchaseByShopIdSchema
from infras.read_db.repos.purchase_repo import (
    is_exclude_canceled, is_exclude_draft, is_exclude_not_paid, is_exclude_paid,
    is_exclude_partial_paid, is_exclude_outstanding, is_exclude_non_outstanding,
    is_exclude_return, is_exclude_non_return
)
from sqlalchemy.dialects.postgresql import insert
from hyperlocal_platform.core.decorators.db_session_handler_dec import start_db_transaction
from hyperlocal_platform.core.enums.timezone_enum import TimeZoneEnum
from typing import Optional,List
from icecream import ic
from core.data_formats.enums.purchase_enums import PurchaseTypeEnums,PurchaseViewsEnums



class PurchaseRepo:
    def __init__(self, session:AsyncSession):
        self.session=session
        self.purchase_cols=(
            Purchase.id,
            Purchase.shop_id,
            Purchase.date,
            Purchase.invoice_no,
            Purchase.type,
            Purchase.status,
            Purchase.purchase_view,
            Purchase.sequence_id,
            Purchase.ui_id,
            Purchase.supplier_id,
            Purchase.gst_infos,
            Purchase.charges_infos,
            Purchase.additional_infos,
            Purchase.item_infos,
            Purchase.calculation_infos,
            Purchase.payment_infos,
            Purchase.version,
            Purchase.update_count,
            Purchase.max_updates,
            Purchase.created_at,
            Purchase.updated_at
        )

        self.item_cols=(
            PurchaseItems.id,
            PurchaseItems.product_id,
            PurchaseItems.variant_id,
            PurchaseItems.batch_id,
            PurchaseItems.serial_numbers,
            PurchaseItems.gst,
            PurchaseItems.stocks,
            PurchaseItems.stocks_before,
            PurchaseItems.stocks_after,
        )

        self.pricing_cols=(
            PurchaseItemsPricing.id,
            PurchaseItemsPricing.buy_price,
            PurchaseItemsPricing.sell_price,
        )

        self.stl_cols=(
            PurchaseItemsStoragelocation.id,
            PurchaseItemsStoragelocation.name,
        )

        self.rop_cols=(
            PurchaseItemsReorderPoint.id,
            PurchaseItemsReorderPoint.reorder_point,
        )

    @start_db_transaction
    async def get_next_sequence(self, shop_id: str, start_from: int) -> int:
        from sqlalchemy import text
        seq_name = f"seq_purchase_{shop_id.replace('-', '_').lower()}"
        await self.session.execute(text(f"CREATE SEQUENCE IF NOT EXISTS {seq_name} START WITH {start_from}"))
        res = await self.session.execute(text(f"SELECT nextval('{seq_name}')"))
        return res.scalar_one()

    @start_db_transaction
    async def create_bulk_purchase(self,data:List[Purchase]):
        if data:
            self.session.add_all(data)
        return True
    
    @start_db_transaction
    async def create_bulk_items(self,data:List[PurchaseItems]):
        if data:
            self.session.add_all(data)
        return True
    

    @start_db_transaction
    async def create_bulk_pricing(self,data:List[PurchaseItemsPricing]):
        if data:
            self.session.add_all(data)
        return True
    

    @start_db_transaction
    async def create_bulk_stl(self,data:List[PurchaseItemsStoragelocation]):
        if data:
            self.session.add_all(data)
        return True
    

    @start_db_transaction
    async def create_bulk_rop(self,data:List[PurchaseItemsReorderPoint]):
        if data:
            self.session.add_all(data)
        return True


    @start_db_transaction
    async def update_bulk_purchase(self, data: List[UpdatePurchaseDbSchema]):
        if not data:
            return True
        for d in data:
            val_dict = d.model_dump(mode="json", exclude_unset=True, exclude_none=True, exclude=['shop_id'])
            if "id" in val_dict:
                p_id = val_dict.pop("id")
                if "purchase_date" in val_dict and "date" not in val_dict:
                    val_dict["date"] = val_dict.pop("purchase_date")
                elif "purchase_date" in val_dict:
                    val_dict.pop("purchase_date")

                if "date" in val_dict and isinstance(val_dict["date"], str):
                    from datetime import datetime
                    try:
                        val_dict["date"] = datetime.fromisoformat(val_dict["date"].replace("Z", "+00:00"))
                    except Exception:
                        pass

                stmt = (
                    update(Purchase)
                    .where(Purchase.id == p_id, Purchase.shop_id == d.shop_id)
                    .values(**val_dict)
                )
                await self.session.execute(stmt)
        return True

    @start_db_transaction
    async def update_bulk_item(self, data: List[UpdatePurchaseItemsDbSchema]):
        if not data:
            return True
        for d in data:
            val_dict = d.model_dump(mode="json", exclude_unset=True)
            if "id" in val_dict:
                i_id = val_dict.pop("id")
                ic("update_bulk_item val_dict =>", i_id, val_dict)
                stmt = (
                    update(PurchaseItems)
                    .where(PurchaseItems.id == i_id)
                    .values(**val_dict)
                )
                await self.session.execute(stmt)
        return True

    @start_db_transaction
    async def delete_bulk_items(self, item_ids: List[str]):
        if not item_ids:
            return True
        await self.session.execute(
            delete(PurchaseItems).where(PurchaseItems.id.in_(item_ids))
        )
        await self.session.execute(
            delete(PurchaseItemsPricing).where(PurchaseItemsPricing.purchase_item_id.in_(item_ids))
        )
        await self.session.execute(
            delete(PurchaseItemsStoragelocation).where(PurchaseItemsStoragelocation.purchase_item_id.in_(item_ids))
        )
        await self.session.execute(
            delete(PurchaseItemsReorderPoint).where(PurchaseItemsReorderPoint.purchase_item_id.in_(item_ids))
        )
        return True
    
    @start_db_transaction
    async def update_bulk_pricing(
        self,
        data: list[UpdatePurchasePricingDbSchema]
    ):
        if not data:
            return True

        stmt = (
            PurchaseItemsPricing.__table__.update()
            .where(
                PurchaseItemsPricing.purchase_item_id == bindparam("b_purchase_item_id"),
                PurchaseItemsPricing.purchase_id == bindparam("b_purchase_id"),
            )
       
            .values(
                buy_price=bindparam("buy_price"),
                sell_price=bindparam("sell_price"),
            )
        )

        res=await self.session.execute(
            stmt,
            [
                {
                    "b_purchase_item_id": item.purchase_item_id,
                    "b_purchase_id": item.purchase_id,
                    "buy_price": item.buy_price,
                    "sell_price": item.sell_price,
                }
                for item in data
            ],
        )

        ic(res.rowcount)
        return True
    

    @start_db_transaction
    async def update_bulk_stl(
        self,
        data: list[UpdateStorageLocationDbSchema]
    ):
        if not data:
            return True

        stmt = (
            PurchaseItemsStoragelocation.__table__.update()
            .where(
                PurchaseItemsStoragelocation.purchase_item_id == bindparam("b_purchase_item_id"),
                PurchaseItemsStoragelocation.purchase_id == bindparam("b_purchase_id"),
            )
            .values(
                name=bindparam("name")
            )
           
        )

        res=await self.session.execute(
            stmt,
            [
                {
                    "b_purchase_item_id": item.purchase_item_id,
                    "b_purchase_id": item.purchase_id,
                    "name": item.name
                }
                for item in data
            ],
        )

        ic(res.rowcount)
        return True
    

    @start_db_transaction
    async def update_bulk_rop(
        self,
        data: list[UpdateReorderPointDbSchema]
    ):
        if not data:
            return True

        stmt = (
            PurchaseItemsReorderPoint.__table__.update()
            .where(
                PurchaseItemsReorderPoint.purchase_item_id == bindparam("b_purchase_item_id"),
                PurchaseItemsReorderPoint.purchase_id == bindparam("b_purchase_id"),
            )
            .values(
                reorder_point=bindparam("rop")
            )
           
        )

        res=await self.session.execute(
            stmt,
            [
                {
                    "b_purchase_item_id": item.purchase_item_id,
                    "b_purchase_id": item.purchase_id,
                    "rop": item.reorder_point
                }
                for item in data
            ],
        )

        ic(res.rowcount)
        return True
    
    @start_db_transaction
    async def delete_purchase(self, data: DeletePurchaseDbSchema):
        try:
            # 1. Fetch item ids for this purchase
            items_stmt = select(PurchaseItems.id).where(or_(PurchaseItems.purchase_id == data.id, PurchaseItems.purchase_id == str(data.id)))
            item_ids = (await self.session.execute(items_stmt)).scalars().all()
            if item_ids:
                await self.session.execute(delete(PurchaseItemsPricing).where(PurchaseItemsPricing.purchase_item_id.in_(item_ids)))
                await self.session.execute(delete(PurchaseItemsStoragelocation).where(PurchaseItemsStoragelocation.purchase_item_id.in_(item_ids)))
                await self.session.execute(delete(PurchaseItemsReorderPoint).where(PurchaseItemsReorderPoint.purchase_item_id.in_(item_ids)))
                await self.session.execute(delete(PurchaseItems).where(PurchaseItems.id.in_(item_ids)))

            # 2. Delete custom fields
            try:
                from ..models.customfield_model import PurchaseCustomFieldsValues
                await self.session.execute(delete(PurchaseCustomFieldsValues).where(PurchaseCustomFieldsValues.purchase_id == data.id))
            except Exception:
                pass

            # 3. Delete purchase
            stmt = (
                delete(Purchase)
                .where(
                    or_(Purchase.id == data.id, Purchase.ui_id == data.id),
                    Purchase.shop_id == data.shop_id
                )
                .returning(*self.purchase_cols)
            )
            res = (await self.session.execute(stmt)).mappings().all()
            return res
        except Exception as ex:
            ic("Error deleting purchase from Postgres:", ex)
            return []

    async def delete_for_bulk(self, shop_id: str, identifier: str) -> Optional[dict]:
        """Delete a purchase belonging to shop_id by id or ui_id, cleaning all child FK tables."""
        from ..models.customfield_model import PurchaseCustomFieldsValues
        from ..models.purchase_model import PurchaseHistory, PurchaseReturnItems

        lookup_stmt = select(Purchase.id, Purchase.ui_id, Purchase.supplier_id).where(
            Purchase.shop_id == shop_id,
            or_(Purchase.id == identifier, Purchase.ui_id == identifier),
        )
        existing = (await self.session.execute(lookup_stmt)).mappings().first()
        if not existing:
            return None

        pg_id = existing["id"]
        ui_id = existing.get("ui_id")
        match_ids = list({val for val in (pg_id, ui_id, identifier) if val})

        item_ids = (
            await self.session.execute(select(PurchaseItems.id).where(PurchaseItems.purchase_id == pg_id))
        ).scalars().all()
        return_ids = (
            await self.session.execute(select(PurchaseReturns.id).where(PurchaseReturns.purchase_id == pg_id))
        ).scalars().all()

        ret_item_conds = []
        if return_ids:
            ret_item_conds.append(PurchaseReturnItems.return_id.in_(return_ids))
        if item_ids:
            ret_item_conds.append(PurchaseReturnItems.purchase_item_id.in_(item_ids))
        if ret_item_conds:
            await self.session.execute(delete(PurchaseReturnItems).where(or_(*ret_item_conds)))

        await self.session.execute(delete(PurchaseReturns).where(PurchaseReturns.purchase_id == pg_id))
        await self.session.execute(delete(PurchaseHistory).where(PurchaseHistory.purchase_id == pg_id))
        await self.session.execute(delete(PurchaseItemsPricing).where(PurchaseItemsPricing.purchase_id == pg_id))
        await self.session.execute(delete(PurchaseItemsStoragelocation).where(PurchaseItemsStoragelocation.purchase_id == pg_id))
        await self.session.execute(delete(PurchaseItemsReorderPoint).where(PurchaseItemsReorderPoint.purchase_id == pg_id))
        if item_ids:
            await self.session.execute(delete(PurchaseItems).where(PurchaseItems.id.in_(item_ids)))
        await self.session.execute(
            delete(PurchaseCustomFieldsValues).where(
                PurchaseCustomFieldsValues.shop_id == shop_id,
                PurchaseCustomFieldsValues.purchase_id.in_(match_ids),
            )
        )

        del_stmt = (
            delete(Purchase)
            .where(Purchase.id == pg_id, Purchase.shop_id == shop_id)
            .returning(*self.purchase_cols)
        )
        deleted_row = (await self.session.execute(del_stmt)).mappings().first()
        return dict(deleted_row) if deleted_row else {
            "id": pg_id,
            "ui_id": ui_id,
            "supplier_id": existing.get("supplier_id"),
        }
    
    async def get_purchases(self,data:GetAllPurchaseSchemas):
        from datetime import datetime, timezone
        offset=data.offset-1 if data.offset>0 else 0
        cursor=offset*data.limit

        conds = []
        search_q = getattr(data, 'query', None) or getattr(data, 'q', None)
        if search_q:
            search_term = f"%{search_q}%"
            conds.append(or_(
                Purchase.id.ilike(search_term),
                Purchase.ui_id.ilike(search_term),
                Purchase.invoice_no.ilike(search_term),
                Purchase.supplier_id.ilike(search_term)
            ))
        if getattr(data, 'from_date', None):
            try:
                from_dt = datetime.strptime(data.from_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                conds.append(Purchase.created_at >= from_dt)
            except Exception:
                pass
        if getattr(data, 'to_date', None):
            try:
                to_date_str = data.to_date
                if len(to_date_str) <= 10:
                    to_date_str += ' 23:59:59'
                to_dt = datetime.strptime(to_date_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                conds.append(Purchase.created_at <= to_dt)
            except Exception:
                pass
        
        if getattr(data, 'status', None):
            conds.append(Purchase.status == data.status)

        if getattr(data, 'payment_status', None):
            conds.append(Purchase.payment_status.ilike(f"%{data.payment_status}%"))

        if getattr(data, 'payment_method', None):
            pm_val = str(data.payment_method).strip().upper()
            if pm_val in ("CREDIT", "ON_CREDIT", "ON CREDIT"):
                conds.append(or_(
                    func.cast(Purchase.payment_infos, String).ilike("%CREDIT%"),
                    Purchase.outstanding_amount > 0,
                    Purchase.payment_status.in_(["PENDING", "UNPAID", "NOT-PAID", "NOT_PAID", "PARTIAL"])
                ))
            elif pm_val in ("BANK", "BANK_TRANSFER", "BANK TRANSFER"):
                conds.append(func.cast(Purchase.payment_infos, String).ilike("%BANK%"))
            else:
                conds.append(func.cast(Purchase.payment_infos, String).ilike(f"%{pm_val}%"))
        
        status_nin = []
        if is_exclude_canceled(data) or getattr(data, 'outstanding', None) or is_exclude_non_outstanding(data):
            status_nin.extend(["CANCELED", "canceled", "CANCELLED", "cancelled"])
        if is_exclude_draft(data):
            status_nin.extend(["DRAFT", "draft", "Draft"])
        if status_nin:
            conds.append(Purchase.status.notin_(list(set(status_nin))))

        ex_ret = is_exclude_return(data)
        ex_non_ret = is_exclude_non_return(data)
        if ex_ret and ex_non_ret:
            conds.append(literal(False))
        elif ex_ret:
            conds.append(not_(exists(select(1).where(PurchaseReturns.purchase_id == Purchase.id))))
        elif ex_non_ret:
            conds.append(exists(select(1).where(PurchaseReturns.purchase_id == Purchase.id)))

        stmt = (
            select(Purchase)
            .options(
                selectinload(Purchase.items).selectinload(PurchaseItems.pricing_infos),
                selectinload(Purchase.items).selectinload(PurchaseItems.storage_locations),
                selectinload(Purchase.items).selectinload(PurchaseItems.reorder_point)
            )
        )
        if conds:
            stmt = stmt.where(and_(*conds))

        stmt = stmt.order_by(Purchase.created_at.desc()).offset(offset=cursor).limit(limit=data.limit)
        res = (await self.session.execute(stmt)).scalars().all()
        ic(res)
        return res
    
    async def get_purchase_by_shop_id(self,data:GetPurchaseByShopIdSchema):
        from datetime import datetime, timezone
        offset=data.offset-1 if data.offset>0 else 0
        cursor=offset*data.limit

        conds = [Purchase.shop_id == data.shop_id]
        if getattr(data, 'supplier_id', None):
            conds.append(Purchase.supplier_id == data.supplier_id)
        search_q = getattr(data, 'query', None) or getattr(data, 'q', None)
        if search_q:
            search_term = f"%{search_q}%"
            conds.append(or_(
                Purchase.id.ilike(search_term),
                Purchase.ui_id.ilike(search_term),
                Purchase.invoice_no.ilike(search_term),
                Purchase.supplier_id.ilike(search_term)
            ))
        if getattr(data, 'from_date', None):
            try:
                from_dt = datetime.strptime(data.from_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                conds.append(Purchase.created_at >= from_dt)
            except Exception:
                pass
        if getattr(data, 'to_date', None):
            try:
                to_date_str = data.to_date
                if len(to_date_str) <= 10:
                    to_date_str += ' 23:59:59'
                to_dt = datetime.strptime(to_date_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                conds.append(Purchase.created_at <= to_dt)
            except Exception:
                pass

        if getattr(data, 'status', None):
            conds.append(Purchase.status == data.status)

        if getattr(data, 'payment_status', None):
            conds.append(Purchase.payment_status.ilike(f"%{data.payment_status}%"))

        if getattr(data, 'payment_method', None):
            pm_val = str(data.payment_method).strip().upper()
            if pm_val in ("CREDIT", "ON_CREDIT", "ON CREDIT"):
                conds.append(or_(
                    func.cast(Purchase.payment_infos, String).ilike("%CREDIT%"),
                    Purchase.outstanding_amount > 0,
                    Purchase.payment_status.in_(["PENDING", "UNPAID", "NOT-PAID", "NOT_PAID", "PARTIAL"])
                ))
            elif pm_val in ("BANK", "BANK_TRANSFER", "BANK TRANSFER"):
                conds.append(func.cast(Purchase.payment_infos, String).ilike("%BANK%"))
            else:
                conds.append(func.cast(Purchase.payment_infos, String).ilike(f"%{pm_val}%"))

        status_nin_shop = []
        if is_exclude_canceled(data) or getattr(data, 'outstanding', None) or is_exclude_non_outstanding(data):
            status_nin_shop.extend(["CANCELED", "canceled", "CANCELLED", "cancelled"])
        if is_exclude_draft(data):
            status_nin_shop.extend(["DRAFT", "draft", "Draft"])
        if status_nin_shop:
            conds.append(Purchase.status.notin_(list(set(status_nin_shop))))

        ex_ret_shop = is_exclude_return(data)
        ex_non_ret_shop = is_exclude_non_return(data)
        if ex_ret_shop and ex_non_ret_shop:
            conds.append(literal(False))
        elif ex_ret_shop:
            conds.append(not_(exists(select(1).where(PurchaseReturns.purchase_id == Purchase.id))))
        elif ex_non_ret_shop:
            conds.append(exists(select(1).where(PurchaseReturns.purchase_id == Purchase.id)))

        include_meta = bool(getattr(data, "include_meta", False))
        total_count = None
        if include_meta:
            count_stmt = select(func.count(Purchase.id)).where(and_(*conds))
            total_count = int((await self.session.execute(count_stmt)).scalar_one() or 0)

        stmt = (
            select(Purchase)
            .where(and_(*conds))
            .options(
                selectinload(Purchase.items).selectinload(PurchaseItems.pricing_infos),
                selectinload(Purchase.items).selectinload(PurchaseItems.storage_locations),
                selectinload(Purchase.items).selectinload(PurchaseItems.reorder_point)
            )
            .order_by(Purchase.created_at.desc(), Purchase.id.asc())
            .offset(offset=cursor).limit(limit=data.limit)
        )

        res = (await self.session.execute(stmt)).scalars().all()
        ic(res)
        if include_meta:
            return {"purchases": list(res), "total_count": total_count or 0}
        return res
    

    async def get_purchase_by_id(self,data:GetPurchaseByIdSchema):

        stmt = (
            select(Purchase)
            .where(
                Purchase.shop_id==data.shop_id,
                Purchase.id==data.id
            )
            .options(
                selectinload(Purchase.items).selectinload(PurchaseItems.pricing_infos),
                selectinload(Purchase.items).selectinload(PurchaseItems.storage_locations),
                selectinload(Purchase.items).selectinload(PurchaseItems.reorder_point)
            )
        )

        res = (await self.session.execute(stmt)).scalars().one_or_none()
        ic(res)
        return res
    

    async def find_existing_invoice(self, shop_id: str, invoice_no: str, supplier_id: Optional[str] = None) -> Optional[Purchase]:
        if not invoice_no:
            return None
        conds = [
            Purchase.shop_id == shop_id,
            Purchase.invoice_no == invoice_no,
            Purchase.status.notin_(["CANCELED", "canceled", "CANCELLED", "cancelled"])
        ]
        if supplier_id:
            conds.append(Purchase.supplier_id == supplier_id)
        stmt = (
            select(Purchase)
            .where(and_(*conds))
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalars().one_or_none()

    async def verify_invoice_exists(self, invoice_no: str, shop_id: str, exclude_purchase_id: str = None):
        if not invoice_no:
            return False
        conds = [
            Purchase.invoice_no == invoice_no,
            Purchase.shop_id == shop_id,
            Purchase.status.notin_(["CANCELED", "canceled", "CANCELLED", "cancelled"])
        ]
        if exclude_purchase_id:
            conds.append(Purchase.id != exclude_purchase_id)
        stmt = (
            select(Purchase.id)
            .where(and_(*conds))
            .limit(1)
        )

        res = (await self.session.execute(stmt)).scalar_one_or_none()
        ic(res)
        return res is not None

    @start_db_transaction
    async def delete_child_items_by_purchase_id(self, purchase_id: str):
        from ..models.purchase_model import (
            PurchaseItems, PurchaseItemsPricing,
            PurchaseItemsStoragelocation, PurchaseItemsReorderPoint
        )
        await self.session.execute(delete(PurchaseItemsPricing).where(PurchaseItemsPricing.purchase_id == purchase_id))
        await self.session.execute(delete(PurchaseItemsStoragelocation).where(PurchaseItemsStoragelocation.purchase_id == purchase_id))
        await self.session.execute(delete(PurchaseItemsReorderPoint).where(PurchaseItemsReorderPoint.purchase_id == purchase_id))
        await self.session.execute(delete(PurchaseItems).where(PurchaseItems.purchase_id == purchase_id))
        return True

    @start_db_transaction
    async def create_history(self, purchase_id: str, version: str, purchase_data: dict):
        from ..models.purchase_model import PurchaseHistory
        import uuid
        history = PurchaseHistory(
            id=str(uuid.uuid4()),
            purchase_id=purchase_id,
            version=version,
            purchase_data=purchase_data
        )
        self.session.add(history)
        await self.session.flush()
        return history

    async def get_history_by_purchase_id(self, purchase_id: str) -> List[dict]:
        from ..models.purchase_model import PurchaseHistory
        stmt = select(PurchaseHistory).where(PurchaseHistory.purchase_id == purchase_id).order_by(PurchaseHistory.created_at.asc())
        history_records = (await self.session.execute(stmt)).scalars().all()
        return [
            {
                "version": record.version,
                "created_at": record.created_at,
                "purchase_data": record.purchase_data
            }
            for record in history_records
        ]

