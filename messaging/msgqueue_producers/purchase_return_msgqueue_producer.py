from core.utils.user_context import get_activity_log_user_info
import datetime
from typing import Any, Dict, List
from icecream import ic
from ..main import RabbitMQMessagingConfig
from hyperlocal_platform.core.utils.uuid_generator import generate_uuid

from infras.primary_db.main import AsyncInventoryLocalSession
from infras.primary_db.models.purchase_model import PurchaseReturns, PurchaseReturnItems
from infras.primary_db.repos.return_repo import ReturnRepo
from infras.read_db.repos.purchase_repo import PurchaseReadDbRepo
from infras.read_db.main import PURCHAESE_COLLECTION
from schemas.v1.purchase_schemas.request_schema import GetPurchaseByIdSchema

class MessagingQueuePurchaseReturnProducer:
    def __init__(self, headers: dict, payload: dict, saga_datas: dict):
        self.headers = headers
        self.payload = payload
        self.saga_datas = saga_datas

    async def create_return(self):
        ic(self.headers, self.payload, self.saga_datas)

        execution = self.saga_datas.get('execution', {})
        current_step = execution.get('step')
        datas = self.saga_datas.get("data", {})
        purchase_return_payload = datas.get("purchase_return")

        rabbitmq_msg_obj = RabbitMQMessagingConfig()

        if not purchase_return_payload:
            ic("Missing 'purchase_return' in saga data context.")
            return {"success": False, "reason": "Missing required payload data"}

        return_toadd = purchase_return_payload.get("return_toadd")
        return_items_toadd = purchase_return_payload.get("return_items_toadd")
        ic(return_toadd, return_items_toadd)

        if current_step == "PRODUCT_VERIFY_UPDATE":
            try:
                async with AsyncInventoryLocalSession() as session:
                    return_repo_obj = ReturnRepo(session=session)

                    allowed_return_cols = {'id', 'ui_id', 'sequence_id', 'purchase_id', 'shop_id', 'supplier_id', 'total_refund_amount', 'total_refund_qty', 'payment_infos', 'status', 'created_at', 'updated_at'}
                    return_pg_dict = {k: v for k, v in return_toadd.items() if k in allowed_return_cols}
                    await return_repo_obj.create_return_with_items(
                        return_obj=PurchaseReturns(**return_pg_dict),
                        return_items=[PurchaseReturnItems(**{k: v for k, v in itm.items() if k in ('id', 'return_id', 'purchase_item_id', 'product_id', 'quantity', 'entered_qty', 'entered_unit', 'refund_amount', 'reason')}) for itm in return_items_toadd]
                    )

                    ic("Purchase Return Process Completed in Primary DB")

                    purchase_id = return_toadd.get("purchase_id")
                    shop_id = return_toadd.get("shop_id")

                    if purchase_id and shop_id:
                        existing_purchase = await PurchaseReadDbRepo.get_by_id(GetPurchaseByIdSchema(id=purchase_id, shop_id=shop_id))
                        if existing_purchase:
                            if "returns" not in existing_purchase or existing_purchase["returns"] is None:
                                existing_purchase["returns"] = []

                            return_items_formatted = []
                            for itm in return_items_toadd:
                                formatted_item = {
                                    "id": itm.get("id"),
                                    "purchase_item_id": itm.get("purchase_item_id"),
                                    "product_id": itm.get("product_id"),
                                    "quantity": itm.get("quantity", 0),
                                    "entered_qty": itm.get("entered_qty"),
                                    "entered_unit": itm.get("entered_unit"),
                                    "refund_amount": itm.get("refund_amount", 0.0),
                                    "reason": itm.get("reason", "")
                                }

                                original_item = next((orig for orig in existing_purchase.get("items", []) if orig.get("id") == itm.get("purchase_item_id")), None)
                                orig_buy_price = 0.0
                                orig_gst = itm.get("gst") or "0%"
                                if original_item:
                                    orig_pricing = original_item.get("pricing_infos")
                                    buy_from_pricing = 0.0
                                    if isinstance(orig_pricing, dict):
                                        buy_from_pricing = float(orig_pricing.get("buy_price", 0.0) or 0.0)
                                    elif isinstance(orig_pricing, list) and len(orig_pricing) > 0 and isinstance(orig_pricing[0], dict):
                                        buy_from_pricing = float(orig_pricing[0].get("buy_price", 0.0) or 0.0)

                                    orig_buy_price = float(original_item.get("buy_price") or buy_from_pricing or itm.get("buy_price", 0.0) or 0.0)
                                    orig_gst = original_item.get("gst") or itm.get("gst") or orig_gst
                                    formatted_item.update({
                                        "name": original_item.get("name"),
                                        "ui_id": original_item.get("ui_id"),
                                        "category_infos": original_item.get("category_infos"),
                                        "unit_infos": original_item.get("unit_infos"),
                                        "variant_infos": original_item.get("variant_infos"),
                                        "batch_infos": original_item.get("batch_infos"),
                                        "serialno_infos": itm.get("serialno_infos") or [],
                                        "buy_price": orig_buy_price,
                                        "sell_price": original_item.get("sell_price"),
                                        "gst": orig_gst
                                    })
                                else:
                                    formatted_item.update({
                                        "buy_price": itm.get("buy_price", 0.0),
                                        "gst": orig_gst,
                                    })

                                item_gst_amt = itm.get("gst_amount")
                                if item_gst_amt is None or (item_gst_amt == 0 and float(itm.get("quantity", 0)) > 0 and orig_buy_price > 0):
                                    try:
                                        gst_clean = float(str(orig_gst).replace('%', '').strip())
                                        item_gst_amt = round(float(itm.get("quantity", 0)) * orig_buy_price * (gst_clean / 100.0), 2)
                                    except Exception:
                                        item_gst_amt = 0.0
                                formatted_item["gst_amount"] = item_gst_amt

                                return_items_formatted.append(formatted_item)

                                # Update root items in MongoDB document
                                for existing_item in existing_purchase.get("items", []):
                                    if existing_item.get("id") == itm.get("purchase_item_id"):
                                        curr_returned = existing_item.get("returned_quantity") or 0.0
                                        existing_item["returned_quantity"] = curr_returned + float(itm.get("quantity", 0))

                                        curr_returned_amt = existing_item.get("returned_amount") or 0.0
                                        existing_item["returned_amount"] = curr_returned_amt + float(itm.get("refund_amount", 0.0))

                                        if "returns" not in existing_item or existing_item["returns"] is None:
                                            existing_item["returns"] = []

                                        existing_item["returns"].append({
                                            "id": return_toadd.get("id"),
                                            "purchase_item_id": itm.get("purchase_item_id"),
                                            "quantity": itm.get("quantity", 0),
                                            "entered_qty": itm.get("entered_qty"),
                                            "entered_unit": itm.get("entered_unit"),
                                            "serialno_infos": itm.get("serialno_infos") or [],
                                            "refund_amount": itm.get("refund_amount", 0.0),
                                            "reason": itm.get("reason", ""),
                                            "created_at": return_toadd.get("created_at")
                                        })
                                        break

                            tot_gst = return_toadd.get("total_gst_amount", 0.0)
                            if not tot_gst or tot_gst == 0.0:
                                tot_gst = round(sum(f.get("gst_amount", 0.0) for f in return_items_formatted), 2)

                            ret_pay_infos = return_toadd.get("payment_infos", {}) or {}
                            if isinstance(ret_pay_infos, dict):
                                ret_pay_infos["total_gst_amount"] = tot_gst
                                ret_pay_infos["gst_amount"] = tot_gst
                                if "return_value" not in ret_pay_infos or ret_pay_infos.get("return_value") == 0:
                                    ret_pay_infos["return_value"] = return_toadd.get("total_refund_amount", 0.0)
                                if "cash_refund" not in ret_pay_infos or (ret_pay_infos.get("cash_refund") == 0 and return_toadd.get("total_refund_amount", 0.0) > 0):
                                    adjusted = float(ret_pay_infos.get("adjusted_against_outstanding", 0.0) or 0.0)
                                    ret_pay_infos["cash_refund"] = max(0.0, round(return_toadd.get("total_refund_amount", 0.0) - adjusted, 2))

                            new_return = {
                                "id": return_toadd.get("id"),
                                "ui_id": return_toadd.get("ui_id"),
                                "sequence_id": return_toadd.get("sequence_id"),
                                "status": return_toadd.get("status", "COMPLETED"),
                                "total_refund_amount": return_toadd.get("total_refund_amount", 0.0),
                                "total_refund_qty": return_toadd.get("total_refund_qty", 0.0),
                                "total_gst_amount": tot_gst,
                                "payment_infos": ret_pay_infos,
                                "created_at": return_toadd.get("created_at"),
                                "updated_at": return_toadd.get("updated_at"),
                                "items": return_items_formatted
                            }
                            existing_purchase["returns"].append(new_return)

                            # Recalculate purchase outstanding & payment status after return
                            total_cost = float(existing_purchase.get("total_cost") or 0.0)
                            if total_cost == 0.0:
                                item_infos = existing_purchase.get("item_infos") or {}
                                total_cost = float(item_infos.get("total_pur_cost", 0.0) + item_infos.get("total_gst_amount", 0.0))
                            
                            all_refunds = sum(float(r.get("total_refund_amount") or 0.0) for r in existing_purchase.get("returns", []))
                            paid_amount = sum(float(p.get("amount") or 0.0) for p in existing_purchase.get("payment_infos", []))
                            
                            net_cost = max(0.0, round(total_cost - all_refunds, 2))
                            new_invoice_outstanding = max(0.0, round(net_cost - paid_amount, 2))
                            
                            existing_purchase["outstanding_amount"] = new_invoice_outstanding
                            if new_invoice_outstanding == 0.0:
                                existing_purchase["payment_status"] = "COMPLETED"
                            elif paid_amount == 0.0:
                                existing_purchase["payment_status"] = "NOT-PAID"
                            else:
                                existing_purchase["payment_status"] = "PARTIALY-PAID"

                            await PURCHAESE_COLLECTION.update_one(
                                {"shop_id": shop_id, "$or": [{"purchase_id": purchase_id}, {"id": purchase_id}]},
                                {"$set": existing_purchase}
                            )

                            import asyncio
                            from infras.read_db.repos.purchase_repo import PurchaseStatsReadDbRepo, SupplierStatsReadDbRepo
                            asyncio.create_task(PurchaseStatsReadDbRepo.update_stats(shop_id))
                            supplier_id = existing_purchase.get("supplier_id") or (existing_purchase.get("supplier") or {}).get("supplier_id")
                            if supplier_id:
                                asyncio.create_task(SupplierStatsReadDbRepo.update_supplier_stats(shop_id, supplier_id))

                        try:
                            pur_ui_id = (existing_purchase.get("ui_id") or existing_purchase.get("invoice_no") or purchase_id) if existing_purchase else purchase_id
                            invoice_no = existing_purchase.get("invoice_no") if existing_purchase else None
                            pur_name = f"{invoice_no} ({pur_ui_id})" if (invoice_no and pur_ui_id and invoice_no != pur_ui_id) else (pur_ui_id or invoice_no)
                            rabbitmq_msg_obj = RabbitMQMessagingConfig()
                            await rabbitmq_msg_obj.publish_event(
                                routing_key="activity_logs.routing.key",
                                exchange_name="activity_logs.exchange",
                                payload={
                                    "shop_id": shop_id,
                                    **get_activity_log_user_info(datas.get("user_infos") or datas.get("user_info") or purchase_return_payload.get("user_infos") or purchase_return_payload.get("user_info") or current_user_ctx.get()),
                                    "service": "Purchase-Order",
                                    "action": "RETURN",
                                    "entity_type": "PURCHASE-RETURN",
                                    "entity_id": str(pur_ui_id),
                                    "entity_name": str(pur_name),
                                    "description": f"Returned purchase {pur_name}",
                                    "changes": [{"field": "id", "before": str(pur_ui_id), "after": "RETURN"}]
                                },
                                headers={}
                            )
                        except Exception as e:
                            ic(f"Failed to publish activity log: {e}")

                        try:
                            # Update supplier ledger if there is a refund amount
                            total_refund = return_toadd.get("total_refund_amount", 0.0)
                            if total_refund > 0:
                                invoice_no = existing_purchase.get("invoice_no") or existing_purchase.get("ui_id") or purchase_id
                                supplier_id = existing_purchase.get("supplier_id") or (existing_purchase.get("supplier") or {}).get("supplier_id")
                                if supplier_id:
                                    p_infos = return_toadd.get("payment_infos", {}) or {}
                                    cash_refund = float(p_infos.get("cash_refund") or 0.0)
                                    adjusted_amt = float(p_infos.get("adjusted_against_outstanding") or 0.0)
                                    refund_method = (
                                        p_infos.get("payment_method") or 
                                        p_infos.get("method") or 
                                        p_infos.get("mode") or 
                                        p_infos.get("type") or 
                                        ""
                                    )
                                    ret_ui_id = return_toadd.get("ui_id") or return_toadd.get("id") or ""
                                    
                                    if cash_refund > 0 and adjusted_amt > 0:
                                        pay_method = f"{refund_method.upper()} REFUND / ADJUSTED" if refund_method else "RETURN REFUND / ADJUSTED"
                                        notes_text = f"Purchase return refund for Invoice {invoice_no} ({ret_ui_id}). Cash refund: ₹{cash_refund:.2f}, Adjusted: ₹{adjusted_amt:.2f}"
                                    elif cash_refund > 0:
                                        pay_method = f"{refund_method.upper()} REFUND" if refund_method and refund_method.upper() != "ADJUSTED" else "CASH REFUND"
                                        notes_text = f"Purchase return refund for Invoice {invoice_no} ({ret_ui_id}). Refund amount: ₹{cash_refund:.2f}"
                                    else:
                                        pay_method = "ADJUSTED"
                                        notes_text = f"Purchase return adjusted against outstanding for Invoice {invoice_no} ({ret_ui_id}). Amount: ₹{adjusted_amt:.2f}"

                                    if p_infos.get("reason"):
                                        notes_text += f". Reason: {p_infos.get('reason')}"

                                    rounded_refund = round(float(total_refund), 2)
                                    rounded_outstanding = round(float(new_invoice_outstanding), 2)
                                    supplier_payload = {
                                        "shop_id": shop_id,
                                        "id": supplier_id,
                                        "outstanding_infos": {"amount": rounded_refund},
                                        "type": "DECREMENT",
                                        "entity_name": "PURCHASE_RETURN",
                                        "entity_id": str(return_toadd.get("id") or purchase_id),
                                        "invoice_no": str(invoice_no or ""),
                                        "payment_method": pay_method,
                                        "cleared_amount": rounded_refund,
                                        "outstanding_amount": rounded_outstanding,
                                        "notes": notes_text,
                                        "from_purchase_service": True
                                    }

                                    # 1. Primary async path: publish to RabbitMQ
                                    rmq_published = False
                                    try:
                                        rmq_published = await rabbitmq_msg_obj.publish_event(
                                            routing_key="suppliers.service.routing.key",
                                            exchange_name="suppliers.service.exchange",
                                            payload=supplier_payload,
                                            headers={
                                                **self.headers.copy(),
                                                "body": supplier_payload,
                                                "entity_name": "update_supllier_outstanding",
                                                "service_name": "SUPPLIERS"
                                            }
                                        )
                                    except Exception as rmq_err:
                                        ic(f"RabbitMQ publish to supplier service failed: {rmq_err}")
                                        rmq_published = False

                                    # 2. Fallback to direct HTTP call only if RabbitMQ publish failed or returned falsy
                                    if not rmq_published:
                                        try:
                                            import os, httpx
                                            supplier_service_url = os.getenv("SUPPLIER_SERVICE_URL", "http://127.0.0.1:8002")
                                            async with httpx.AsyncClient(timeout=5.0) as client:
                                                http_res = await client.put(
                                                    f"{supplier_service_url}/suppliers/outstanding",
                                                    json=supplier_payload
                                                )
                                                ic(f"Supplier service HTTP fallback result: {http_res.status_code}")
                                        except Exception as http_err:
                                            ic(f"HTTP fallback to supplier service failed: {http_err}")
                        except Exception as e:
                            ic(f"Failed to process supplier ledger update: {e}")


                        try:
                            analytics_payload = {
                                "shop_id": shop_id,
                                "entity_name": "PURCHASE",
                                "entity_id": str(purchase_id),
                                "action": "RETURN"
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
                            ic(f"Failed to publish analytics event: {e}")

                try:
                    from helpers.emit_notification import emit_notification
                    import asyncio
                    executing_user_id = datas.get("executing_user_id")
                    asyncio.create_task(emit_notification(
                        title="Purchase Return Processed",
                        message=f"Purchase return for purchase '{purchase_id}' has been successfully processed.",
                        type="info",
                        user_id=executing_user_id or shop_id,
                        additional_metadata={"purchase_id": purchase_id}
                    ))
                except Exception as notification_error:
                    ic(f"Notification error: {notification_error}")

                return {
                    "success": True,
                    "execution": None
                }
            except Exception as e:
                try:
                    from helpers.emit_notification import emit_notification
                    import asyncio
                    executing_user_id = datas.get("executing_user_id")
                    asyncio.create_task(emit_notification(
                        title="Purchase Return Failed",
                        message=f"Failed to process return for purchase '{return_toadd.get('purchase_id')}': {str(e)}",
                        type="error",
                        user_id=executing_user_id or return_toadd.get("shop_id")
                    ))
                except Exception as notification_error:
                    ic(f"Notification error: {notification_error}")
                raise e
