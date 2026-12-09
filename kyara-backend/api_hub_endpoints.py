"""Fixed endpoint templates and parameter allowlists for the API Hub.

A caller may only name an endpoint that exists here. Every parameter is
declared with a type, a length bound and, where relevant, a pattern, so the
model cannot smuggle a path, a query fragment or a URL through an argument.
Unknown parameters are rejected rather than ignored.
"""

from __future__ import annotations

import re
from typing import Any

NUMBER = "number"
STRING = "string"
ENUM = "enum"

_PATH_SAFE = re.compile(r"^[A-Za-z0-9 .'\-]{1,64}$")
_CODE = re.compile(r"^[A-Z]{3}$")
_CODE_LIST = re.compile(r"^[A-Z,]{1,64}$")
_FIELDS = re.compile(r"^[A-Za-z,]{1,200}$")
_TEXT = re.compile(r"^[A-Za-z0-9 _/+\-]{1,64}$")
_QUERY = re.compile(r"^[^\x00-\x1f<>]{1,200}$")

ENDPOINTS: dict[str, dict[str, dict[str, Any]]] = {
    "open-meteo": {
        "forecast": {
            "method": "GET",
            "path": "/forecast",
            "params": {
                "latitude": {"type": NUMBER, "required": True, "min": -90, "max": 90},
                "longitude": {"type": NUMBER, "required": True, "min": -180, "max": 180},
                "current": {"type": STRING, "required": False, "pattern": _TEXT},
                "timezone": {"type": STRING, "required": False, "pattern": _TEXT},
            },
        }
    },
    "nominatim": {
        "search": {
            "method": "GET",
            "path": "/search",
            "params": {
                "q": {"type": STRING, "required": True, "pattern": _QUERY},
                "format": {"type": ENUM, "required": False, "choices": ["json", "jsonv2"]},
                "limit": {"type": NUMBER, "required": False, "min": 1, "max": 20},
            },
        },
        "reverse": {
            "method": "GET",
            "path": "/reverse",
            "params": {
                "lat": {"type": NUMBER, "required": True, "min": -90, "max": 90},
                "lon": {"type": NUMBER, "required": True, "min": -180, "max": 180},
                "format": {"type": ENUM, "required": False, "choices": ["json", "jsonv2"]},
            },
        },
    },
    "frankfurter": {
        "latest": {
            "method": "GET",
            "path": "/latest",
            "params": {
                "base": {"type": STRING, "required": False, "pattern": _CODE},
                "symbols": {"type": STRING, "required": False, "pattern": _CODE_LIST},
            },
        },
        "currencies": {"method": "GET", "path": "/currencies", "params": {}},
    },
    "restcountries": {
        "all": {
            "method": "GET",
            "path": "/all",
            "params": {"fields": {"type": STRING, "required": False, "pattern": _FIELDS}},
        },
        "name": {
            "method": "GET",
            "path": "/name/{name}",
            "params": {"name": {"type": STRING, "required": True, "pattern": _PATH_SAFE, "path": True}},
        },
    },
}


class EndpointError(ValueError):
    """Raised for an unknown endpoint or an invalid parameter."""


def endpoint(provider: str, name: str) -> dict[str, Any]:
    table = ENDPOINTS.get(str(provider or "").strip())
    if not table:
        raise EndpointError(f"no endpoints declared for provider {provider!r}")
    spec = table.get(str(name or "").strip())
    if not isinstance(spec, dict):
        raise EndpointError(f"unknown endpoint {name!r} for provider {provider!r}")
    return spec


def names(provider: str) -> list[str]:
    return sorted((ENDPOINTS.get(str(provider or "").strip()) or {}).keys())


def validate_params(provider: str, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a clean parameter dict or raise ``EndpointError``."""
    spec = endpoint(provider, name)
    declared: dict[str, dict[str, Any]] = spec.get("params") or {}
    given = dict(params or {})
    unknown = sorted(set(given) - set(declared))
    if unknown:
        raise EndpointError(f"unknown parameter(s): {', '.join(unknown)}")
    clean: dict[str, Any] = {}
    for key, rule in declared.items():
        if key not in given or given[key] is None:
            if rule.get("required"):
                raise EndpointError(f"missing required parameter {key!r}")
            continue
        value = given[key]
        kind = rule.get("type")
        if kind == NUMBER:
            if isinstance(value, bool):
                raise EndpointError(f"{key} must be a number")
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise EndpointError(f"{key} must be a number") from exc
            low, high = rule.get("min"), rule.get("max")
            if low is not None and number < float(low):
                raise EndpointError(f"{key} is below {low}")
            if high is not None and number > float(high):
                raise EndpointError(f"{key} is above {high}")
            clean[key] = int(number) if number.is_integer() else number
            continue
        if not isinstance(value, str):
            raise EndpointError(f"{key} must be a string")
        text = value.strip()
        if kind == ENUM:
            if text not in (rule.get("choices") or []):
                raise EndpointError(f"{key} must be one of {rule.get('choices')}")
            clean[key] = text
            continue
        pattern = rule.get("pattern")
        if pattern is not None and not pattern.match(text):
            raise EndpointError(f"{key} has an invalid format")
        clean[key] = text
    return clean


def build_path(provider: str, name: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Split path parameters out of the query string."""
    spec = endpoint(provider, name)
    path = str(spec.get("path") or "/")
    query: dict[str, Any] = {}
    for key, rule in (spec.get("params") or {}).items():
        if key not in params:
            continue
        if rule.get("path"):
            value = str(params[key])
            if "/" in value or ".." in value or "\\" in value:
                raise EndpointError(f"{key} may not contain a path separator")
            path = path.replace("{" + key + "}", value)
        else:
            query[key] = params[key]
    if "{" in path or "}" in path:
        raise EndpointError("unfilled path parameter")
    return path, query
