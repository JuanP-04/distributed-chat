import logging

from flask import Flask, jsonify
from flask.json.provider import DefaultJSONProvider
from redis.exceptions import RedisError
from werkzeug.exceptions import HTTPException

from app.config import Config
from app.errors import ApiError
from app.redis_client import init_redis
from app.routes.config import config_bp
from app.routes.events import events_bp
from app.routes.health import health_bp
from app.routes.messages import messages_bp
from app.routes.presence import presence_bp
from app.routes.rooms import rooms_bp
from app.workers.presence_worker import start_presence_worker
from app.workers.pubsub_worker import start_pubsub_worker

_ERROR_CODES = {
    400: "bad_request",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    422: "unprocessable",
    500: "internal_error",
    503: "unavailable",
}

# o Flask/werkzeug descreve esses erros em inglês; a API responde em português
_MESSAGES = {
    400: "requisição inválida",
    404: "recurso não encontrado",
    405: "método não permitido para este recurso",
    413: "corpo da requisição grande demais",
    500: "erro interno",
    503: "serviço indisponível",
}


def create_app(config_class=Config) -> Flask:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = Flask(__name__, static_folder="../static", static_url_path="/static")
    if isinstance(app.json, DefaultJSONProvider):
        app.json.ensure_ascii = False

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    app.config.from_object(config_class)

    init_redis(app)
    app.register_blueprint(health_bp)
    app.register_blueprint(config_bp)
    app.register_blueprint(rooms_bp)
    app.register_blueprint(messages_bp)
    app.register_blueprint(presence_bp)
    app.register_blueprint(events_bp)

    if app.config["START_PRESENCE_WORKER"]:
        start_presence_worker(app)
    start_pubsub_worker(app)

    @app.errorhandler(ApiError)
    def handle_api_error(err: ApiError):
        return jsonify({"error": err.error, "message": err.message}), err.status_code

    @app.errorhandler(RedisError)
    def handle_redis_error(_err: RedisError):
        return jsonify({"error": "unavailable", "message": "serviço de estado indisponível"}), 503

    @app.errorhandler(HTTPException)
    def handle_http(err: HTTPException):
        status = err.code or 500
        code = _ERROR_CODES.get(status, "error")
        return jsonify({"error": code, "message": _MESSAGES.get(status, err.description)}), status

    @app.errorhandler(Exception)
    def handle_unexpected(_err: Exception):
        app.logger.exception("erro não tratado")
        return jsonify({"error": "internal_error", "message": "erro interno"}), 500

    return app