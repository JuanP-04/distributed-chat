from flask import Flask, jsonify
from redis.exceptions import RedisError
from app.config import Config
from app.redis_client import init_redis
from app.routes.health import health_bp


def create_app(config_class=Config) -> Flask:
    app = Flask(__name__, static_folder="../static", static_url_path="/static")

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    app.config.from_object(config_class)

    init_redis(app)
    app.register_blueprint(health_bp)

    @app.errorhandler(RedisError)
    def handle_redis_error(_err):
        return jsonify({"error": "unavailable", "message": "serviço de estado indisponível"}), 503

    return app