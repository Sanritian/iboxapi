from urllib.parse import unquote_plus, urlsplit, urlunsplit

from app.network import fetch_json


def configuration_api(url: str) -> str:
    parsed = urlsplit(url)
    parameters = []
    for parameter in parsed.query.split("&"):
        key, separator, value = parameter.partition("=")
        if unquote_plus(key) == "ac" and unquote_plus(value) in {"list", "detail", "videolist"}:
            continue
        parameters.append(parameter)
    return urlunsplit(parsed._replace(query="&".join(parameters)))


class JsonVodAdapter:
    type = 1
    label = "JSON 采集接口"

    async def check(self, source: dict) -> str:
        payload = await fetch_json(source["api"])
        if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
            raise ValueError("JSON 可访问，但未识别到采集接口的 list 数组")
        return "接口可用"

    def config(self, source: dict) -> dict:
        return {"key": source["key"], "name": source["name"], "type": self.type, "api": configuration_api(source["api"]), "searchable": int(source["searchable"]), "quickSearch": int(source["searchable"]), "filterable": 0}


ADAPTERS = {1: JsonVodAdapter()}
