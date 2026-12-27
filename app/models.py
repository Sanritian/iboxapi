from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def http_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("请输入不含用户名和密码的 HTTP(S) 地址")
    if parsed.fragment or any(ord(character) < 33 for character in value):
        raise ValueError("地址不能包含片段、空格或控制字符")
    try:
        parsed.port
    except ValueError as error:
        raise ValueError("地址端口无效") from error
    return value


class SourceInput(StrictModel):
    key: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f]+$")
    name: str = Field(min_length=1, max_length=100)
    api: str = Field(min_length=1, max_length=2048)
    group: str = Field(default="默认分组", min_length=1, max_length=60)
    enabled: bool = True
    searchable: bool = True
    order: int = Field(default=0, ge=0, le=1000000)
    notes: str = Field(default="", max_length=1000)
    type: Literal[0, 1, 3] = 1

    @model_validator(mode="after")
    def validate_api(self):
        if self.type != 3:
            http_url(self.api)
        return self


class BatchDeleteInput(StrictModel):
    ids: list[Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]] = Field(min_length=1, max_length=500)


class BatchInput(BatchDeleteInput):
    enabled: bool


class LiveSourceInput(StrictModel):
    name: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=1, max_length=4096)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        return http_url(value)


class LiveSourceUpdate(StrictModel):
    name: str = Field(default="", max_length=160)
    url: str = Field(default="", max_length=4096)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        return http_url(value) if value else value


class ImportInput(StrictModel):
    config: dict
    apply: bool = False
    selected_indices: list[Annotated[int, Field(strict=True, ge=1, le=5000)]] | None = Field(default=None, max_length=5000)
    selected_live_indices: list[Annotated[int, Field(strict=True, ge=1, le=5000)]] | None = Field(default=None, max_length=5000)
    include_globals: bool = True
    import_token: str | None = Field(default=None, max_length=100)


class SubscriptionInput(StrictModel):
    url: str = Field(min_length=1, max_length=2048)


class SubscriptionSyncInput(StrictModel):
    revision: str = Field(min_length=64, max_length=64)
    selected: list[Annotated[int, Field(strict=True, ge=1, le=10000)]] = Field(min_length=1, max_length=10000)


class SubscriptionLinkInput(SubscriptionInput):
    name: str = Field(default="", max_length=100)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        return http_url(value)


class LoginInput(StrictModel):
    username: str = Field(default="admin", min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class SetupInput(StrictModel):
    username: str = Field(default="admin", min_length=1, max_length=64, pattern=r"^[^\s\x00-\x1f\x7f]+$")
    password: str = Field(min_length=12, max_length=1024)
    confirm_password: str = Field(min_length=12, max_length=1024)


class AccountInput(LoginInput):
    current_password: str = Field(min_length=1, max_length=1024)
    username: str = Field(min_length=1, max_length=64, pattern=r"^[^\s\x00-\x1f\x7f]+$")
    password: str | None = Field(default=None, min_length=12, max_length=1024)


class ToggleInput(StrictModel):
    enabled: bool
