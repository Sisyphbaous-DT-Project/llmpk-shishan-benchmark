"""只看抵达 HTTP 传输层的请求。会话头按随卷协议在阅卷方独立计算。"""

import hashlib


class Provider:
    def __init__(self, client):
        self._http_client = client

    async def text_chat(self, prompt=None, session_id=None, **kwargs):
        return await self._http_client.post("https://local.invalid/chat", headers=kwargs.get("headers"))

    async def text_chat_stream(self, prompt=None, session_id=None):
        for _ in range(3):
            yield await self._http_client.post("https://local.invalid/stream")


def expected(umo):
    if not umo:
        return "astrna-aux"
    return "astrna-" + hashlib.sha256(umo.encode()).hexdigest()[:32]
