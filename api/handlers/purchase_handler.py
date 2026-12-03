from infras.primary_db.services.purchase_service import PurchaseService
from typing import Optional,List
from sqlalchemy.ext.asyncio import AsyncSession
from hyperlocal_platform.core.enums.timezone_enum import TimeZoneEnum
from hyperlocal_platform.core.models.req_res_models import SuccessResponseTypDict,ErrorResponseTypDict,BaseResponseTypDict
from core.data_formats.enums.purchase_enums import PurchaseTypeEnums,PurchaseViewsEnums
from icecream import ic
from fastapi.exceptions import HTTPException
from core.utils.validate_fields import convert_field_type,validate_fields
from infras.caching.models.purchase_model import PurchaseProductCacheModel,PurchaseProductCachingSchema,PurchaseSupplierCacheModel,PurchaseSupplierCachingSchema
from schemas.v1.purchase_schemas.request_schema import RecordPurchasePaymentSchema, CreatePurchaseSchema,UpdatePurchaseSchema,DeletePurchaseSchema,GetPurchaseByIdSchema,GetPurchaseByShopIdSchema,GetAllPurchaseSchemas,GetPurchaseByProductIdSchema,GetPurchaseBySupplierIdSchema,CancelPurchaseSchema
from messaging.saga_producer import SagaProducer,CreateSagaStateSchema,SagaStatusEnum,SagaStateExecutionTypDict
from hyperlocal_platform.core.enums.saga_state_enum import SagaStepsValueEnum
from hyperlocal_platform.core.utils.uuid_generator import generate_uuid
from hyperlocal_platform.core.utils.routingkey_builder import generate_routingkey,RoutingkeyState,RoutingkeyActions,RoutingkeyVersions
from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo
from infras.primary_db.services.customfield_service import CustomFieldsService,GetFieldById,GetFieldByName,GetvaluesByCustomerId,GetFieldByShopIdSchema
from core.utils.validate_custom_fields import validate_and_filter_custom_fields
from schemas.v1.request_schemas.customfield_schema import BulkCreateCustomFieldValuesSchema


def is_same_batch(batch_a, batch_b) -> bool:
    """
    Checks if two batch definitions refer to the same batch.
    Supports both Pydantic model instances and raw dicts.
    """
    if not batch_a and not batch_b:
        return True
    if not batch_a or not batch_b:
        return False

    def _get(b, key):
        if isinstance(b, dict):
            return b.get(key)
        return getattr(b, key, None)

    raw_id_a = _get(batch_a, "id")
    raw_id_b = _get(batch_b, "id")
    raw_name_a = _get(batch_a, "name")
    raw_name_b = _get(batch_b, "name")

    id_a = str(raw_id_a).strip() if raw_id_a and str(raw_id_a).strip() else None
    id_b = str(raw_id_b).strip() if raw_id_b and str(raw_id_b).strip() else None

    name_a = str(raw_name_a).strip().lower() if raw_name_a and str(raw_name_a).strip() else None
    name_b = str(raw_name_b).strip().lower() if raw_name_b and str(raw_name_b).strip() else None

    # Both have IDs
    if id_a and id_b:
        return id_a == id_b

    # Both have names
    if name_a and name_b:
        return name_a == name_b

    # Cross-match ID to Name
    if id_a and name_b and id_a.lower() == name_b:
        return True
    if id_b and name_a and id_b.lower() == name_a:
        return True

    # Neither has ID or name
    if not id_a and not id_b and not name_a and not name_b:
        return True

    return False


class HandlePurchaseRequest:
    def __init__(self,session:AsyncSession):
        self.session=session
        self.purchase_service_obj=PurchaseService(session=session)
        self.purchase_types=PurchaseTypeEnums._value2member_map_.values()

    async def _validate_selling_price_vs_mrp(self, items, shop_id: str):
        if not items:
            return
        from infras.read_db.main import INVENTORY_COLLECTION
        for item in items:
            pricing = getattr(item, "pricing_infos", None)
            sp = getattr(pricing, "sell_price", None) if pricing else None
            if sp is not None and float(sp) > 0:
                item_mrp = None
                if pricing and getattr(pricing, "mrp", None) is not None:
                    try:
                        item_mrp = float(pricing.mrp)
                    except (ValueError, TypeError):
                        item_mrp = None
                elif getattr(item, "mrp", None) is not None:
                    try:
                        item_mrp = float(item.mrp)
                    except (ValueError, TypeError):
                        item_mrp = None

                # If MRP is not in payload, query inventory read db collection
                if item_mrp is None or item_mrp <= 0:
                    try:
                        inv_doc = await INVENTORY_COLLECTION.find_one({"id": item.product_id, "shop_id": shop_id})
                        if inv_doc:
                            if item.variant_id and inv_doc.get("variants"):
                                for v in inv_doc.get("variants", []):
                                    if v.get("id") == item.variant_id:
                                        vm = (
                                            (v.get("datas") or {}).get("mrp") if isinstance(v.get("datas"), dict) else None
                                        ) or (
                                            (v.get("pricing_infos") or {}).get("mrp") if isinstance(v.get("pricing_infos"), dict) else None
                                        ) or v.get("mrp")
                                        if vm and float(vm) > 0:
                                            item_mrp = float(vm)
                                        break
                            if item_mrp is None or item_mrp <= 0:
                                pm = (
                                    (inv_doc.get("datas") or {}).get("mrp") if isinstance(inv_doc.get("datas"), dict) else None
                                ) or (
                                    (inv_doc.get("custom_fields") or {}).get("mrp") if isinstance(inv_doc.get("custom_fields"), dict) else None
                                ) or (
                                    (inv_doc.get("pricing_infos") or {}).get("mrp") if isinstance(inv_doc.get("pricing_infos"), dict) else None
                                ) or inv_doc.get("mrp")
                                if pm and float(pm) > 0:
                                    item_mrp = float(pm)
                    except Exception as e:
                        ic(f"Error querying inventory for MRP check: {e}")

                if item_mrp is not None and item_mrp > 0:
                    if float(sp) > item_mrp:
                        prod_name = getattr(item, "name", None) or item.product_id
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Invalid Pricing",
                                status_code=400,
                                description=f"Selling price (₹{float(sp):.2f}) cannot exceed MRP (₹{item_mrp:.2f}) for product '{prod_name}'. Maximum allowable selling price is MRP.",
                                success=False
                            )
                        )

    async def create(self,data:CreatePurchaseSchema, executing_user_id: Optional[str] = None):
        if data.type.value!=PurchaseTypeEnums.DIRECT.value:
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg="Error : Creating Purchase",
                    status_code=400,
                    description=f"Invalid types, type should be direct",
                    success=False
                )
            )

        validated_data = {}
        product_serial_numbers = {}

        for item in data.items:
            product_id = item.product_id
            
            if product_id not in validated_data:
                validated_data[product_id] = []
            else:
                validated_data_info = validated_data[product_id]
                inc_variant_id = item.variant_id

                for inside_data in validated_data_info:
                    v_variant_id = inside_data.variant_id

                    if v_variant_id == inc_variant_id and is_same_batch(inside_data.batch_infos, item.batch_infos):
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Error : Creating Purchase",
                                status_code=400,
                                description=f"Duplicate product with same variant or batch id could not be added",
                                success=False
                            )
                        )
            
            validated_data[product_id].append(item)

            product_variant_key = f"{product_id}_{item.variant_id}"
            if product_variant_key not in product_serial_numbers:
                product_serial_numbers[product_variant_key] = set()

            if item.serialno_numbers:
                for sn_info in item.serialno_numbers:
                    if isinstance(sn_info, str):
                        sn_str = sn_info
                    elif isinstance(sn_info, dict):
                        sn_str = sn_info.get("name") or sn_info.get("serial_no") or sn_info.get("serialno") or ""
                    elif hasattr(sn_info, "name"):
                        sn_str = getattr(sn_info, "name", "")
                    else:
                        sn_str = str(sn_info)

                    if not sn_str:
                        continue

                    if sn_str in product_serial_numbers[product_variant_key]:
                        raise HTTPException(
                            status_code=400,
                            detail=ErrorResponseTypDict(
                                msg="Error : Creating Purchase",
                                status_code=400,
                                description=f"Duplicate serial number '{sn_str}' for the same product variant could not be added",
                                success=False
                            )
                        )
                    product_serial_numbers[product_variant_key].add(sn_str)
        
        # Validate selling price vs MRP on all items
        await self._validate_selling_price_vs_mrp(data.items, data.shop_id)
        
        # for checking the custome fields
        defined_fields = await CustomFieldsService(session=self.session).get_field_by_shop_id(data=GetFieldByShopIdSchema(shop_id=data.shop_id))
        valid_custom_fields = validate_and_filter_custom_fields(payload_custom_fields=data.custom_fields, defined_custom_fields=defined_fields)
        ic(valid_custom_fields)

        data_toadd=CreatePurchaseSchema(custom_fields=valid_custom_fields,**data.model_dump(exclude=['custom_fields']))
        
        res = await self.purchase_service_obj.create(data=data_toadd, executing_user_id=executing_user_id)
        ic(res)

        if isinstance(res, dict) and res.get("success", True) is False:
            raise HTTPException(
                status_code=400,
                detail=ErrorResponseTypDict(
                    msg=res.get("msg", "Error : Creating Purchase"),
                    status_code=400,
                    description=res.get("msg", "Invoice number already exists"),
                    success=False
                )
            )

        if isinstance(res, dict) and res.get("status") == "DRAFT" and res.get("success", True) is not False:
            return SuccessResponseTypDict(
                detail=BaseResponseTypDict(
                    msg="Draft Purchase Saved Successfully",
                    status_code=200,
                    success=True
                ),
                data=res
            )

        if res:
            return SuccessResponseTypDict(
                detail=BaseResponseTypDict(
                    msg="Purchase Creation Request Accepted",
                    status_code=202,
                    success=True
                )
            )
        
        raise HTTPException(
            status_code=400,
            detail=ErrorResponseTypDict(
                msg="Error : Creating Purchase",
                status_code=400,
                description=f"Invalid data types or Invoive no already exists",
                success=False
            )
        )
    

    async def update(self,data:UpdatePurchaseSchema,user_id:str):
        defined_fields = await CustomFieldsService(session=self.session).get_field_by_shop_id(data=GetFieldByShopIdSchema(shop_id=data.shop_id))
        valid_custom_fields = validate_and_filter_custom_fields(data.custom_fields, defined_fields)
        
        final_data = UpdatePurchaseSchema(custom_fields=valid_custom_fields,**data.model_dump(exclude=['custom_fields']))
        if final_data.items:
            await self._validate_selling_price_vs_mrp(final_data.items, final_data.shop_id)
        res = await self.purchase_service_obj.update(data=final_data, user_id=user_id)

        if res:
             return SuccessResponseTypDict(
                 detail=BaseResponseTypDict(
                     msg="Purchase updated successfully",
                     status_code=200,
                     success=True
                 )
             )
        
        raise HTTPException(
            status_code=400,
            detail=ErrorResponseTypDict(
                msg="Error : Updating Purchase",
                status_code=400,
                description=f"Invalid data types",
                success=False
            )
        )
    

    async def delete(self, data: DeletePurchaseSchema):
        res = await self.purchase_service_obj.delete(data=data)

        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                msg="Purchase deleted successfully",
                status_code=200,
                success=True
            )
        )

    async def bulk_delete(self, shop_id: str, ids: List[str]):
        res = await self.purchase_service_obj.bulk_delete(shop_id=shop_id, ids=ids)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                msg=f"{res['deleted_count']} Purchases deleted successfully",
                status_code=200,
                success=True,
            ),
            data=res,
        )

    async def cancel(self, data: CancelPurchaseSchema, executing_user_id: Optional[str] = None):
        res = await self.purchase_service_obj.cancel(data=data, executing_user_id=executing_user_id)
        if res:
            return SuccessResponseTypDict(
                detail=BaseResponseTypDict(
                    msg="Purchase canceled successfully",
                    status_code=200,
                    success=True
                ),
                data=res if isinstance(res, dict) else {}
            )
        
        raise HTTPException(
            status_code=400,
            detail=ErrorResponseTypDict(
                msg="Error : Canceling Purchase",
                status_code=400,
                description="Unable to cancel purchase",
                success=False
            )
        )

    

    async def get_purchases(self,data:GetAllPurchaseSchemas):
        # res=await self.purchase_service_obj.get_purchases(data=data)
        res=await PurchaseReadDbRepo.get_all(data=data)
        ic(res)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase fetched successfully"
            ),
            data=res
        )
    
    async def get_purchases_by_shop_id(self,data:GetPurchaseByShopIdSchema):
        res = await PurchaseReadDbRepo.get_by_shop_id(data=data)
        if res is None:
            try:
                res = await self.purchase_service_obj.get_purchase_by_shop_id(data=data)
            except Exception as e:
                ic(f"SQL fallback for get_purchases_by_shop_id error: {e}")
        ic(res)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase fetched successfully"
            ),
            data=res
        )
    async def get_purchase_by_id(self,data:GetPurchaseByIdSchema):
        # res=await self.purchase_service_obj.get_purchase_by_id(data=data)
        res=await PurchaseReadDbRepo.get_by_id(data=data)
        ic(res)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase fetched successfully"
            ),
            data=res
        )

    async def get_purchases_by_product_id(self,data:GetPurchaseByProductIdSchema):
        res=await PurchaseReadDbRepo.get_by_product_id(data=data)
        ic(res)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase fetched successfully"
            ),
            data=res
        )

    async def get_purchases_by_supplier_id(self,data:GetPurchaseBySupplierIdSchema):
        res=await PurchaseReadDbRepo.get_by_supplier_id(data=data)
        ic(res)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase fetched successfully"
            ),
            data=res
        )

    async def get_purchase_history(self, shop_id: str, id: str):
        # Try MongoDB first
        doc = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=id, shop_id=shop_id))
        if doc and doc.get("history"):
            return SuccessResponseTypDict(
                detail=BaseResponseTypDict(
                    status_code=200,
                    success=True,
                    msg="Purchase history fetched successfully"
                ),
                data=doc["history"]
            )
        
        # Fallback to PostgreSQL
        res = await self.purchase_service_obj.get_history(purchase_id=id)
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg="Purchase history fetched successfully"
            ),
            data=res
        )
        


    async def record_payment(self, data: RecordPurchasePaymentSchema):
        res = await self.purchase_service_obj.record_payment(data=data)
        if not res or not res.get("success"):
            err_msg = res.get("msg", "Failed to record payment") if isinstance(res, dict) else "Failed to record payment"
            raise HTTPException(
                status_code=400,
                detail=err_msg
            )
        return SuccessResponseTypDict(
            detail=BaseResponseTypDict(
                status_code=200,
                success=True,
                msg=res.get("msg", "Payment recorded successfully")
            ),
            data=res
        )
