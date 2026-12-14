"""统一 API 错误类型和错误载荷。"""

from __future__ import annotations

from typing import Optional


class ApiError(Exception):
    """带 HTTP 状态码和稳定错误码的业务异常。"""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


def error_payload(message: str, code: Optional[str] = None) -> dict:
    payload = {"error": message}
    if code:
        payload["code"] = code
    return payload
