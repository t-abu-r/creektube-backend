from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from directchat.presence import PresenceConsumer


class PresencePrivacyPayloadTests(IsolatedAsyncioTestCase):
    def _record(self, mode="public", show_online=True, show_watching=False,
                **overrides):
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
        # build_presence_payload reads privacy from record.user.profile
        # (see PresenceConsumer._privacy_from_record), so the settings have to
        # live there rather than on a mocked get_privacy().
        values["user"] = SimpleNamespace(
            username="creek",
            profile=SimpleNamespace(
                presence_mode=mode,
                presence_show_online=show_online,
                presence_show_watching=show_watching,
            ),
        )
        return SimpleNamespace(**values)

    async def _payload(
        self,
        mode,
        show_online=True,
        show_watching=False,
        is_follower=True,
        is_self=False,
        **record,
    ):
        consumer = PresenceConsumer()
        return await consumer.build_presence_payload(
            self._record(
                mode=mode,
                show_online=show_online,
                show_watching=show_watching,
                **record,
            ),
            is_follower=is_follower,
            is_self=is_self,
        )

    async def test_public_shows_status_to_followers_and_nonfollowers(self):
        follower = await self._payload("public")
        nonfollower = await self._payload("public", is_follower=False)
        self.assertEqual(follower["status"], "online")
        self.assertEqual(follower["activity"]["id"], "42")
        self.assertEqual(nonfollower["status"], "online")
        self.assertIsNone(nonfollower["activity"])

    async def test_private_shows_status_and_activity_to_followers_only(self):
        follower = await self._payload("private")
        nonfollower = await self._payload("private", is_follower=False)
        self.assertEqual(follower["status"], "online")
        self.assertEqual(follower["activity"]["id"], "42")
        self.assertEqual(nonfollower["status"], "offline")
        self.assertIsNone(nonfollower["activity"])

    async def test_private_override_does_not_reveal_to_nonfollowers(self):
        follower = await self._payload("private", share_watching=True)
        nonfollower = await self._payload(
            "private", share_watching=True, is_follower=False
        )
        self.assertEqual(follower["activity"]["title"], "A clip")
        self.assertEqual(nonfollower["status"], "offline")
        self.assertIsNone(nonfollower["activity"])

    async def test_custom_follower_toggles_are_respected(self):
        watching = await self._payload(
            "custom", show_online=False, show_watching=True
        )
        online_only = await self._payload(
            "custom", show_online=True, show_watching=False
        )
        self.assertEqual(watching["status"], "online")
        self.assertEqual(watching["activity"]["id"], "42")
        self.assertEqual(online_only["status"], "online")
        self.assertIsNone(online_only["activity"])

    async def test_custom_nonfollower_is_offline(self):
        payload = await self._payload(
            "custom",
            show_online=True,
            show_watching=True,
            is_follower=False,
        )
        self.assertEqual(payload["status"], "offline")
        self.assertIsNone(payload["activity"])

    async def test_invisible_status_is_offline_even_for_public_followers(self):
        payload = await self._payload("public", status="invisible")
        self.assertEqual(payload["status"], "offline")
        self.assertIsNone(payload["activity"])

    async def test_dnd_is_visible_to_followers(self):
        payload = await self._payload("private", status="dnd")
        self.assertEqual(payload["status"], "dnd")

    async def test_offline_record_is_always_offline(self):
        payload = await self._payload("public", is_online=False)
        self.assertEqual(payload["status"], "offline")
        self.assertIsNone(payload["activity"])