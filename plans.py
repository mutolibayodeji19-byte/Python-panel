"""Hosting plans and prices (naira). Edit PLANS to change what customers can order.

memory_mb 0 means "unlimited" in Pterodactyl. Disk and CPU are the limits that
come with each plan; change them here if you want bigger or smaller servers.
"""

PLANS = [
    {"key": "1gb", "label": "1 GB", "memory_mb": 1024, "disk_mb": 1024, "cpu": 100, "price": 500},
    {"key": "2gb", "label": "2 GB", "memory_mb": 2048, "disk_mb": 2048, "cpu": 100, "price": 1000},
    {"key": "3gb", "label": "3 GB", "memory_mb": 3072, "disk_mb": 3072, "cpu": 200, "price": 1500},
    {"key": "4gb", "label": "4 GB", "memory_mb": 4096, "disk_mb": 4096, "cpu": 200, "price": 1700},
    {"key": "5gb", "label": "5 GB", "memory_mb": 5120, "disk_mb": 5120, "cpu": 300, "price": 2000},
    {"key": "6gb", "label": "6 GB", "memory_mb": 6144, "disk_mb": 6144, "cpu": 300, "price": 2500},
    {"key": "7gb", "label": "7 GB", "memory_mb": 7168, "disk_mb": 7168, "cpu": 300, "price": 3000},
    {"key": "unlimited", "label": "Unlimited", "memory_mb": 0, "disk_mb": 20480, "cpu": 0, "price": 3500},
]

RUNTIMES = ("python", "node")


def get_plan(key):
    for plan in PLANS:
        if plan["key"] == key:
            return plan
    return None


def create_payload(name, runtime, plan):
    """Body the panel sends to the worker to create a Pterodactyl server."""
    return {
        "name": name,
        "runtime": runtime,
        "memory_mb": plan["memory_mb"],
        "disk_mb": plan["disk_mb"],
        "cpu": plan["cpu"],
    }
