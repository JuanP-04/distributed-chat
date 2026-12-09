import os


class Config:
    REDIS_HOST: str = os.getenv("REDIS_HOST", "localhost")
    REDIS_PORT: int = int(os.getenv("REDIS_PORT", "6379"))
    HISTORY_SIZE: int = int(os.getenv("HISTORY_SIZE", "200"))
    PRESENCE_TIMEOUT: int = int(os.getenv("PRESENCE_TIMEOUT", "30"))
    HEARTBEAT_INTERVAL: int = int(os.getenv("HEARTBEAT_INTERVAL", "10"))
    IDEMPOTENCY_TTL: int = int(os.getenv("IDEMPOTENCY_TTL", "86400"))
    PRESENCE_CHECK_INTERVAL: float = float(os.getenv("PRESENCE_CHECK_INTERVAL", "2"))
    MAX_CONTENT_LENGTH: int = int(os.getenv("MAX_CONTENT_LENGTH", "65536"))
    START_PRESENCE_WORKER: bool = os.getenv("START_PRESENCE_WORKER", "true").lower() == "true"