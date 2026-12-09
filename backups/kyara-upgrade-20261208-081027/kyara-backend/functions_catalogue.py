"""Dynamic capability catalogue for KYARA - /functions endpoint.

Built from the actual tool registry, connector status, and verified integrations.
No hardcoded lists - reflects what's actually available.
"""
from __future__ import annotations

import time
from typing import Any

import policy
import tools


def build_connectors() -> dict[str, dict[str, Any]]:
    """Check status of all external connectors."""
    connectors: dict[str, dict[str, Any]] = {}
    
    # WhatsApp
    try:
        from adapters import whatsapp
        wa_status = whatsapp.status()
        connectors["whatsapp"] = {
            "name": "WhatsApp",
            "type": "messaging",
            "status": "READY" if wa_status.get("logged_in") else "REQUIRES PAIRING",
            "verified": wa_status.get("logged_in", False),
            "operations": ["search", "compose", "send", "save_contact", "menu"],
            "details": wa_status.get("message", ""),
        }
    except Exception as e:
        connectors["whatsapp"] = {
            "name": "WhatsApp", "type": "messaging", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # Browser (Chrome/Edge via CDP)
    try:
        from adapters import managed
        browsers = []
        for b in ["chrome", "edge", "brave"]:
            if b in managed.PORTS:
                st = managed.status(b)
                browsers.append({
                    "name": b, "managed": True, "port": managed.PORTS[b],
                    "status": "READY" if st.get("ok") else "NOT RUNNING",
                })
            else:
                browsers.append({"name": b, "managed": False, "status": "NOT CONFIGURED"})
        connectors["browser"] = {
            "name": "Web Browser", "type": "web",
            "status": "READY" if any(b["managed"] for b in browsers) else "REQUIRES CONFIGURATION",
            "verified": any(b["managed"] for b in browsers),
            "operations": ["navigate", "search", "tabs", "read", "click", "type", "screenshot"],
            "details": {"browsers": browsers},
        }
    except Exception as e:
        connectors["browser"] = {
            "name": "Web Browser", "type": "web", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    return connectors


def build_more_connectors() -> dict[str, dict[str, Any]]:
    """Additional connectors that depend on config/settings."""
    connectors: dict[str, dict[str, Any]] = {}
    
    # Gmail
    try:
        import api_hub_core
        gmail_status = api_hub_core.snapshot()
        gmail_connected = any(p.get("id") == "gmail" for p in gmail_status.get("providers", []))
        connectors["gmail"] = {
            "name": "Gmail", "type": "email",
            "status": "READY" if gmail_connected else "REQUIRES CONNECTOR",
            "verified": gmail_connected,
            "operations": ["list", "search", "read", "draft", "send"],
            "details": "OAuth pairing required" if not gmail_connected else "Connected",
        }
    except Exception as e:
        connectors["gmail"] = {
            "name": "Gmail", "type": "email", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # Cloud Drive (rclone)
    try:
        import api_hub_core
        cloud_status = api_hub_core.snapshot()
        rclone_connected = any(p.get("id") == "cloud" for p in cloud_status.get("providers", []))
        connectors["cloud_drive"] = {
            "name": "Cloud Drive", "type": "storage",
            "status": "READY" if rclone_connected else "REQUIRES CONNECTOR",
            "verified": rclone_connected,
            "operations": ["ls", "push", "pull", "sheets_list", "sheets_upload", "sheets_export"],
            "details": "rclone config required" if not rclone_connected else "Connected",
        }
    except Exception as e:
        connectors["cloud_drive"] = {
            "name": "Cloud Drive", "type": "storage", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # Telegram
    try:
        from config import settings
        telegram_enabled = settings.telegram_enabled and bool(settings.telegram_token)
        connectors["telegram"] = {
            "name": "Telegram Bot", "type": "messaging",
            "status": "READY" if telegram_enabled else "REQUIRES CONFIGURATION",
            "verified": telegram_enabled,
            "operations": ["send", "receive", "commands"],
            "details": "Bot token configured" if telegram_enabled else "TELEGRAM_BOT_TOKEN not set",
        }
    except Exception as e:
        connectors["telegram"] = {
            "name": "Telegram Bot", "type": "messaging", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # API Hub
    try:
        import api_hub_core
        hub_catalog = api_hub_core.snapshot()
        connectors["api_hub"] = {
            "name": "API Hub", "type": "integration", "status": "READY",
            "verified": True,
            "operations": ["list", "call"],
            "details": f"{len(hub_catalog.get('providers', []))} providers, {len(hub_catalog.get('endpoints', []))} endpoints",
        }
    except Exception as e:
        connectors["api_hub"] = {
            "name": "API Hub", "type": "integration", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # PC Control (UIA)
    connectors["pc_control"] = {
        "name": "PC Control (UIA)", "type": "system", "status": "READY",
        "verified": True,
        "operations": ["win_list", "win_focus", "win_inspect", "win_click", "win_type", "win_keys", 
                       "screen_understand", "screen_vision", "scroll", "explorer", "settings",
                       "app_focus", "open_app", "open_url", "open_first", "system", "volume", "brightness"],
        "details": "Windows UI Automation via uiautomation",
    }
    
    return connectors