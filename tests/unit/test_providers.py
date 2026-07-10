"""Provider registry + normalization tests (no network)."""

from __future__ import annotations

from travel_planner.config import Settings
from travel_planner.providers import registry
from travel_planner.providers.base import Capabilities
from travel_planner.providers.schemas import GuideNote, Offer


class _FakeProvider:
    def __init__(self, pid: str, kind: str, regions: set[str], available: bool) -> None:
        self.id = pid
        self.kind = kind
        self._regions = regions
        self._available = available

    def capabilities(self) -> Capabilities:
        return Capabilities(regions=frozenset(self._regions))

    def is_available(self, settings: Settings) -> bool:  # noqa: ARG002
        return self._available


def test_register_and_get() -> None:
    p = _FakeProvider("zz-test", "guide", {"CN"}, available=True)
    registry.register(p)  # type: ignore[arg-type]
    assert registry.get("guide", "zz-test") is p
    assert p in registry.all_of("guide")


def test_available_filters_by_region_and_credentials() -> None:
    cn_ok = _FakeProvider("cn-ok", "booking", {"CN"}, available=True)
    cn_nokey = _FakeProvider("cn-nokey", "booking", {"CN"}, available=False)
    intl = _FakeProvider("intl", "booking", {"INTL"}, available=True)
    for p in (cn_ok, cn_nokey, intl):
        registry.register(p)  # type: ignore[arg-type]

    got = registry.available("booking", region="CN")
    ids = {p.id for p in got}
    assert "cn-ok" in ids  # region matches + has key
    assert "cn-nokey" not in ids  # no credentials → skipped
    assert "intl" not in ids  # wrong region


def test_real_adapters_registered() -> None:
    import travel_planner.providers  # noqa: F401 - triggers registration

    assert registry.get("guide", "xiaohongshu") is not None
    assert registry.get("booking", "flights") is not None
    assert registry.get("geo", "google") is not None
    assert registry.get("geo", "amap") is not None
    # Region selection: geo has a CN provider (amap) and an INTL provider (google).
    geo_ids = {p.id for p in registry.all_of("geo")}
    assert {"amap", "google"} <= geo_ids


def test_guidenote_normalization() -> None:
    from travel_planner.providers.guide.xiaohongshu import _to_note
    from travel_planner.sources.xiaohongshu import XiaohongshuNote

    raw = XiaohongshuNote(
        keyword="云南",
        note_id="abc123",
        title="云南攻略",
        description="超全云南路线",
        note_url="https://xhs/abc123",
        user_name="小明",
        liked_count=999,
        image_urls=["https://img/1.jpg"],
    )
    note = _to_note(raw)
    assert isinstance(note, GuideNote)
    assert note.provider_id == "xiaohongshu"
    assert note.source_id == "abc123"
    assert note.url == "https://xhs/abc123"
    assert note.likes == 999
    assert note.images == ["https://img/1.jpg"]


def test_offer_price_per_person() -> None:
    offer = Offer(provider_id="flights", kind="flight", price=900.0, passengers=3)
    assert offer.price_per_person == 300.0
