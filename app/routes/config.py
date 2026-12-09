from flask import Blueprint, current_app, jsonify

config_bp = Blueprint("config", __name__)


@config_bp.get("/config")
def get_config():
    # valores que a interface precisa conhecer (o heartbeat segue o do servidor)
    return jsonify(
        {
            "heartbeat_interval": current_app.config["HEARTBEAT_INTERVAL"],
            "presence_timeout": current_app.config["PRESENCE_TIMEOUT"],
        }
    )
