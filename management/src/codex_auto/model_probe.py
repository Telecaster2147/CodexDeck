"""Distinguish an explicit catalog answer from a transient probe failure."""

from enum import Enum

from websockets.exceptions import WebSocketException


class Support(Enum):
    YES = "支持"
    NO = "不支持"
    TIMEOUT = "探测超时"
    TRANSPORT = "连接失败"
    UNVERIFIED = "未确认目标 Home"
    INCOMPLETE = "目录不完整"


def inspect_model(session, binary, env, model, effort) -> Support:
    try:
        # Allow the native server to finish a slow catalog refresh.
        timeout = 8 if effort == "persistent" else 5
        with session(binary, env, timeout, quiet=True) as request:
            if request is None:
                return Support.UNVERIFIED
            params = {"limit": 100, "includeHidden": True}
            for number in range(2, 12):
                result = request(number, "model/list", params)
                catalog = result.get("data") if isinstance(result, dict) else None
                if not isinstance(catalog, list) or not catalog:
                    return Support.INCOMPLETE
                for item in catalog:
                    if not isinstance(item, dict) or not isinstance(item.get("model"), str):
                        return Support.INCOMPLETE
                    if item["model"] != model:
                        continue
                    if effort is None:
                        return Support.YES
                    levels = item.get("supportedReasoningEfforts")
                    if not isinstance(levels, list):
                        return Support.INCOMPLETE
                    if any(isinstance(level, dict) and level.get("reasoningEffort") == effort
                           for level in levels):
                        return Support.YES
                    return Support.NO
                cursor = result.get("nextCursor")
                if cursor is None or cursor == "":
                    return Support.NO
                if not isinstance(cursor, str) or params.get("cursor") == cursor:
                    return Support.INCOMPLETE
                params["cursor"] = cursor
    except TimeoutError:
        return Support.TIMEOUT
    except (OSError, WebSocketException):
        return Support.TRANSPORT
    return Support.INCOMPLETE
