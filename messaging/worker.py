from .main import RabbitMQMessagingConfig, ExchangeType
from .controllers.service_controller import service_main_controller
from .controllers.producer_controller import producer_main_controller
from .msgqueue_consumers.shopconfig_msgqueue_consumer import ShopConfigMsgQueueConsumer
import asyncio
import logging

logger = logging.getLogger(__name__)


async def worker():
    """Run RabbitMQ consumers with automatic reconnection on startup or connection loss."""
    while True:
        rabbitmq_conn = None
        try:
            rabbitmq_conn = await RabbitMQMessagingConfig.get_rabbitmq_connection()
            rabbitmq_msg_obj = RabbitMQMessagingConfig(rabbitMQ_connection=rabbitmq_conn)

            exchanges = [
                {"name": "purchase.service.exchange", "exc_type": ExchangeType.DIRECT},
                {"name": "purchase.producer.exchange", "exc_type": ExchangeType.DIRECT},
                {"name": "purchases.producer.exchange", "exc_type": ExchangeType.DIRECT},
                {"name": "hyperlocal_domain_events", "exc_type": ExchangeType.DIRECT},
            ]
            for exchange in exchanges:
                await rabbitmq_msg_obj.create_exchange(name=exchange["name"], exchange_type=exchange["exc_type"])

            queues = [
                {"exc_name": "purchase.service.exchange", "q_name": "purchase.service.queue", "r_key": "purchase.service.routing.key"},
                {"exc_name": "purchase.producer.exchange", "q_name": "purchase.producer.queue", "r_key": "purchase.producer.routing.key"},
                {"exc_name": "purchases.producer.exchange", "q_name": "purchase.producer.queue", "r_key": "purchases.producer.routing.key"},
                {"exc_name": "hyperlocal_domain_events", "q_name": "purchase_service_shopconfig_q", "r_key": "hyperlocal.shopconfig.updated"},
            ]
            for queue in queues:
                await rabbitmq_msg_obj.create_queue(
                    exchange_name=queue["exc_name"],
                    queue_name=queue["q_name"],
                    routing_key=queue["r_key"],
                )

            consumers = [
                {"q_name": "purchase.service.queue", "handler": service_main_controller},
                {"q_name": "purchase.producer.queue", "handler": producer_main_controller},
            ]
            for consumer in consumers:
                await rabbitmq_msg_obj.consume_event(queue_name=consumer["q_name"], handler=consumer["handler"])

            shop_config_consumer = ShopConfigMsgQueueConsumer()
            await shop_config_consumer.consume()

            logger.info("[PURCHASE WORKER] RabbitMQ consumers registered and active.")
            while not rabbitmq_conn.is_closed:
                await asyncio.sleep(10)

            logger.warning("[PURCHASE WORKER] RabbitMQ connection closed; reconnecting in 5s...")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(f"[PURCHASE WORKER] Worker error: {exc}; retrying in 5s...")
        finally:
            if rabbitmq_conn and not rabbitmq_conn.is_closed:
                try:
                    await rabbitmq_conn.close()
                except Exception:
                    pass

        await asyncio.sleep(5)
