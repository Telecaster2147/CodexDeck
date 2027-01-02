"""Keep only unresolved action IDs from this native connection."""

_REQUESTS = (
    "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
    "item/permissions/requestApproval", "item/tool/requestUserInput",
    "mcpServer/elicitation/request", "item/tool/call",
)


class InterruptedTools:
    def __init__(self):
        self.calls = set()
        self.requests = set()
        self.warned = False

    def pending(self):
        return bool(self.calls or self.requests)

    def item(self, item):
        if not isinstance(item, dict) or item.get("type") != "mcpToolCall":
            return
        key = item.get("id")
        if not isinstance(key, str) or not key:
            return
        if item.get("status") in ("completed", "failed"):
            self.calls.discard(key)
        else:
            self.calls.add(key)

    def observe(self, method, params, request_id, turn):
        if method == "serverRequest/resolved":
            key = params.get("requestId")
            if type(key) in (str, int):
                self.requests.discard(key)
        elif method in _REQUESTS and params.get("turnId") in (turn, None):
            if type(request_id) in (str, int):
                self.requests.add(request_id)
        elif turn and params.get("turnId") == turn:
            if method in ("item/started", "item/completed"):
                self.item(params.get("item"))
            elif method == "item/mcpToolCall/progress":
                key = params.get("itemId")
                if isinstance(key, str) and key:
                    self.calls.add(key)
