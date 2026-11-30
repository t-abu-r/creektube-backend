from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, mock

from directchat.presence import PresenceConsumer


class PresencePrivacyPayloadTests(IsolatedAsyncioTestCase):
    def _record(self, **overrides):
        values = {
            "user_id": 7,
            "status": "online",
            "watching_kind": "video",
            "watching_id": "42",
            "watching_title": "A clip",
            "watching_url": "/video/42",
            "share_watching": False,
        }
        values.update(overrides)
        values["user"] = SimpleNamespace(username="creek")
        return SimpleNamespace(**values)

    async def _payload(self, mode, show_online=True, show_watching=False, **record):
        consumer = PresenceConsumer()
        consumer.get_privacy = mock.AsyncMock(
            return_value=(mode, show_online, show_watching)
        )
        return await consumer.build_presence_payload(self._record(**record))

    async def test_public_shows_online_and_activity(self):
        payload = await self._payload("public")
        self.assertEqual(payload["status"], "online")
        self.assertEqual(payload["activity"]["id"], "42")

    async def test_private_hides_online_and_activity(self):
        payload = await self._payload("private")
        self.assertEqual(payload["status"], "offline")
        self.assertIsNone(payload["activity"])

    async def test_private_activity_override_reveals_both(self):
        payload = await self._payload("private", share_watching=True)
        self.assertEqual(payload["status"], "online")
        self.assertEqual(payload["activity"]["title"], "A clip")

    async def test_custom_can_hide_online_but_show_activity(self):
        payload = await self._payload(
            "custom", show_online=False, show_watching=True
        )
        self.assertEqual(payload["status"], "online")
        self.assertEqual(payload["activity"]["id"], "42")

    async def test_custom_can_hide_watching_only(self):
        payload = await self._payload(
            "custom", show_online=True, show_watching=False
        )
        self.assertEqual(payload["status"], "online")
        self.assertIsNone(payload["activity"])

    async def test_invisible_status_is_offline_even_when_public(self):
        payload = await self._payload("public", status="invisible")
        self.assertEqual(payload["status"], "offline")
        self.assertIsNone(payload["activity"])
