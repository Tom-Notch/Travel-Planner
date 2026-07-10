from travel_planner.sources.xiaohongshu import estimate_search_cost_usd, note_from_item


def test_estimate_search_cost_usd() -> None:
    assert estimate_search_cost_usd(keyword_count=2, max_pages=1) == 0.23


def test_note_from_item_normalizes_search_result() -> None:
    note = note_from_item(
        "大理 小众机位",
        {
            "noteId": "abc123",
            "noteTitle": "洱海边的安静机位",
            "noteDesc": "上午去光线最好",
            "notePageUrl": "https://www.xiaohongshu.com/explore/abc123",
            "userName": "旅行小记",
            "likedCount": "1,234",
            "collectedCount": 56,
            "commentsCount": None,
            "sharedCount": 7.0,
            "postedAt": "1729184563",
            "noteCoverUrl": "",
            "noteImageUrls": ["https://example.com/a.jpg"],
        },
    )

    assert note.keyword == "大理 小众机位"
    assert note.note_id == "abc123"
    assert note.title == "洱海边的安静机位"
    assert note.liked_count == 1234
    assert note.collected_count == 56
    assert note.comments_count is None
    assert note.shared_count == 7
    assert note.posted_at == 1729184563
    assert note.cover_url is None
    assert note.image_urls == ["https://example.com/a.jpg"]
