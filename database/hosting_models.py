from datetime import datetime
from database.database import db


class HostingServer(db.Model):
    __tablename__ = "hosting_servers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    runtime = db.Column(db.String(20), nullable=False)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )
    startup_command = db.Column(
        db.String(500),
        nullable=False,
        default=""
    )

    # Link this project to a real Pterodactyl server.
    pterodactyl_identifier = db.Column(
        db.String(64),
        nullable=True
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        nullable=False
    )


class ServerOrder(db.Model):
    """A customer's request for a server. The owner confirms it, which creates it."""
    __tablename__ = "server_orders"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    runtime = db.Column(db.String(20), nullable=False)
    plan_key = db.Column(db.String(20), nullable=False)
    price = db.Column(db.Integer, nullable=False)
    # pending -> creating -> confirmed, or pending -> rejected
    status = db.Column(db.String(20), nullable=False, default="pending")
    error = db.Column(db.String(300), nullable=True)
    server_id = db.Column(db.Integer, db.ForeignKey("hosting_servers.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    reviewed_at = db.Column(db.DateTime, nullable=True)
