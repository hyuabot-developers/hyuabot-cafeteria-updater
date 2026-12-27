import asyncio
from datetime import datetime, date
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock

from requests.exceptions import ConnectionError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from main import build_request_url, execute_script
from models import BaseModel, Menu, Restaurant, Campus
from scripts.menu import get_menu_data


WEEK_DATES = ["09.13", "09.14", "09.15", "09.16", "09.17", "09.18", "09.19"]
EMPTY_CELL = '<span class="weekly-empty-dash">—</span>'
REAL_PAGE_TABLE = Path(__file__).parent / "fixtures" / "weekly_menu_table.html"


def _item(name: str, price: str = "", desc: str | None = None) -> str:
    html = f'<div class="weekly-text-item"><div class="weekly-item-name">{name}</div>'
    if price:
        html += f'<div class="weekly-item-price">{price}</div>'
    if desc is not None:
        html += f'<div class="weekly-item-desc">{desc}</div>'
    return html + "</div>"


def _same_every_day(cell: str) -> list[str]:
    return [cell] * len(WEEK_DATES)


def _weekly_html(meals: dict[str, list[str]], dates: list[str] = WEEK_DATES) -> str:
    """Build a weekly-table page. `meals` maps a meal label to one cell body per day column."""
    header_cells = "".join(
        '<th class="th-day"><span class="th-day-name">-</span>'
        f'<span class="th-day-date">{d}</span></th>'
        for d in dates
    )
    body_rows = "".join(
        f'<tr><th class="td-meal-label">{label}</th>'
        + "".join(f'<td class="td-menu-cell">{cell or EMPTY_CELL}</td>' for cell in cells)
        + "</tr>"
        for label, cells in meals.items()
    )
    return (
        '<table class="weekly-table"><thead><tr><th class="th-meal">구분</th>'
        f"{header_cells}</tr></thead><tbody>{body_rows}</tbody></table>"
    )


NORMAL_HTML = _weekly_html({
    "조식": _same_every_day(_item("쌀밥", "6,500원") + _item("김치찌개", "6,500원")),
    "중식": _same_every_day(_item("비빔밥", "7,000원")),
    "석식": _same_every_day(_item("돈까스", "7,500원")),
})

EMPTY_HTML = '<div class="fac-empty-msg--center">오늘의 메뉴가 없습니다.</div>'

EMPTY_CELLS_HTML = _weekly_html({
    "조식": _same_every_day(""),
    "중식": _same_every_day(""),
})

NO_PRICE_HTML = _weekly_html({"중식": _same_every_day(_item("오늘의 스프"))})

MALFORMED_HTML = _weekly_html({
    "중식": _same_every_day(
        _item("", "5,000원")
        + '<div class="weekly-text-item"><div class="weekly-item-price">4,000원</div></div>'
    ),
})

DUPLICATE_HTML = _weekly_html({
    "중식": _same_every_day(_item("비빔밥", "7,000원") + _item("비빔밥", "7,000원")),
})

SIDE_DISCH_HTML = _weekly_html({
    "중식": _same_every_day(
        _item("장터해장국", "6,500원", "비엔나야채볶음/그린샐러드")
        + _item("나물비빔밥", "5,500원", "춘권튀김/배추김치")
    ),
})

SIDE_DISCH_EMPTY_DESC_HTML = _weekly_html({
    "조식": _same_every_day(_item("쌀밥", "6,500원", " ")),
})

SIDE_DISCH_NO_DESC_HTML = _weekly_html({
    "중식": _same_every_day(_item("돈까스", "7,000원")),
})

SIDE_DISCH_DUPLICATE_HTML = _weekly_html({
    "중식": _same_every_day(_item("비빔밥", "7,000원", "김치/김치")),
})

# Each day column holds a different dish so tests can tell which column was stored.
PER_DAY_HTML = _weekly_html({
    "중식": [_item(f"메뉴{index}") for index in range(len(WEEK_DATES))],
})

YEAR_END_DATES = ["12.30", "12.31", "01.01", "01.02", "01.03", "01.04", "01.05"]
YEAR_END_HTML = _weekly_html(
    {"중식": [_item(f"메뉴{index}") for index in range(len(YEAR_END_DATES))]},
    dates=YEAR_END_DATES,
)


PAGE_URL = "https://life.hanyang.ac.kr/theme/pages/facilities/detail.php?id=2&date=2026-09-14"


class FakeResponse:
    def __init__(self, html: str):
        self.text = html
        self.url = PAGE_URL


def _card(name: str, src: str | None, desc: str = "") -> str:
    image = (
        f'<img src="{src}" class="menu-card-v__img">' if src is not None else
        '<div class="menu-card-v__fallback"><img src="/theme/assets/img/HYU_logo_singlecolor.svg"></div>'
    )
    return (
        f'<div class="menu-card-v"><div class="menu-card-v__img-wrap">{image}</div>'
        f'<div class="menu-card-v__body"><div class="menu-card-v__name">{name}</div>'
        f'<div class="menu-card-v__desc">{desc}</div></div></div>'
    )


def _daily_html(meals: dict[str, str]) -> str:
    """Build the daily card view. `meals` maps a meal label to its cards."""
    return "".join(
        f'<div class="menu-group"><div class="menu-group__title"><span>{label}</span></div>'
        f'<div class="menu-grid-2col">{cards}</div></div>'
        for label, cards in meals.items()
    )


def _make_session():
    engine = create_engine("sqlite://")
    BaseModel.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _get_all_menus(db_session):
    return db_session.execute(select(Menu)).scalars().all()


class TestBuildRequestUrl:
    def test_add_date_to_url_without_query(self):
        url = build_request_url("https://example.com/menu", datetime(2026, 9, 14))
        assert url == "https://example.com/menu?date=2026-09-14"

    def test_add_date_to_url_with_other_params(self):
        url = build_request_url("https://example.com/menu?id=2", datetime(2026, 9, 14))
        assert "id=2" in url
        assert "date=2026-09-14" in url
        assert url.count("?") == 1

    def test_replace_existing_date(self):
        url = build_request_url(
            "https://example.com/menu?id=2&date=2026-09-13",
            datetime(2026, 9, 14),
        )
        assert "date=2026-09-14" in url
        assert "date=2026-09-13" not in url
        assert "id=2" in url

    def test_no_double_question_mark(self):
        url = build_request_url("https://example.com/menu?id=4", datetime(2026, 9, 14))
        assert url.count("?") == 1

    def test_preserves_scheme_and_host(self):
        url = build_request_url(
            "https://www.hanyang.ac.kr/web/www/cafeteria-menu?id=2",
            datetime(2026, 9, 15),
        )
        assert url.startswith("https://www.hanyang.ac.kr/")


class TestGetMenuData:
    def test_parse_normal_html(self):
        db_session = _make_session()
        response = FakeResponse(NORMAL_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 4
        db_session.close()

    def test_parse_fields_correctly(self):
        db_session = _make_session()
        response = FakeResponse(NORMAL_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        foods = {m.menu_food for m in menus}
        assert foods == {'쌀밥', '김치찌개', '비빔밥', '돈까스'}

        time_types = {m.time_type for m in menus}
        assert time_types == {'조식', '중식', '석식'}

        for m in menus:
            assert m.restaurant_id == 11
            assert m.feed_date == date(2026, 9, 14)

        rice = next(m for m in menus if m.menu_food == '쌀밥')
        assert rice.menu_price == '6,500'
        assert rice.time_type == '조식'
        db_session.close()

    def test_empty_html_no_insert(self):
        db_session = _make_session()
        response = FakeResponse(EMPTY_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 0
        db_session.close()

    def test_empty_cells_no_insert(self):
        db_session = _make_session()
        response = FakeResponse(EMPTY_CELLS_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 0
        db_session.close()

    def test_no_price(self):
        db_session = _make_session()
        response = FakeResponse(NO_PRICE_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 1
        assert menus[0].menu_food == '오늘의 스프'
        assert menus[0].menu_price == ''
        db_session.close()

    def test_malformed_html_skips_empty_items(self):
        db_session = _make_session()
        response = FakeResponse(MALFORMED_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 0
        db_session.close()

    def test_duplicate_items_deduplicated(self):
        db_session = _make_session()
        response = FakeResponse(DUPLICATE_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 1
        assert menus[0].menu_food == '비빔밥'
        db_session.close()

    def test_feed_date_matches_requested_day(self):
        db_session = _make_session()
        response = FakeResponse(NORMAL_HTML)
        day = datetime(2026, 9, 15)
        asyncio.run(get_menu_data(db_session, 12, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 4
        for m in menus:
            assert m.feed_date == date(2026, 9, 15)
        db_session.close()

    def test_only_requested_day_column_is_stored(self):
        db_session = _make_session()
        response = FakeResponse(PER_DAY_HTML)
        day = datetime(2026, 9, 16)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert [m.menu_food for m in menus] == ['메뉴3']
        assert menus[0].feed_date == date(2026, 9, 16)
        db_session.close()

    def test_day_outside_week_inserts_nothing(self):
        db_session = _make_session()
        response = FakeResponse(NORMAL_HTML)
        day = datetime(2026, 9, 20)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 0
        db_session.close()

    def test_year_is_inferred_across_new_year(self):
        db_session = _make_session()
        response = FakeResponse(YEAR_END_HTML)
        day = datetime(2027, 1, 1)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert [m.menu_food for m in menus] == ['메뉴2']
        assert menus[0].feed_date == date(2027, 1, 1)
        db_session.close()

    def test_parses_real_weekly_page_snapshot(self):
        db_session = _make_session()
        response = FakeResponse(REAL_PAGE_TABLE.read_text(encoding="utf-8"))
        day = datetime(2026, 10, 20)
        asyncio.run(get_menu_data(db_session, 1, response, day))

        menus = _get_all_menus(db_session)
        assert menus
        assert {m.feed_date for m in menus} == {date(2026, 10, 20)}
        assert {m.time_type for m in menus} <= {'조식', '중식', '석식'}
        assert any(m.menu_food.startswith('베이컨갈릭볶음밥&계란후라이') for m in menus)
        db_session.close()

    def test_different_restaurant_ids(self):
        for rid in [11, 12, 13, 15]:
            db_session = _make_session()
            response = FakeResponse(NORMAL_HTML)
            day = datetime(2026, 9, 14)
            asyncio.run(get_menu_data(db_session, rid, response, day))

            menus = _get_all_menus(db_session)
            for m in menus:
                assert m.restaurant_id == rid
            db_session.close()

    def test_side_dishes_appended_to_menu_food(self):
        db_session = _make_session()
        response = FakeResponse(SIDE_DISCH_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 2
        foods = {m.menu_food for m in menus}
        assert "장터해장국, 비엔나야채볶음, 그린샐러드" in foods
        assert "나물비빔밥, 춘권튀김, 배추김치" in foods
        db_session.close()

    def test_side_dishes_empty_desc_no_suffix(self):
        db_session = _make_session()
        response = FakeResponse(SIDE_DISCH_EMPTY_DESC_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 1
        assert menus[0].menu_food == "쌀밥"
        db_session.close()

    def test_side_dishes_no_desc_element(self):
        db_session = _make_session()
        response = FakeResponse(SIDE_DISCH_NO_DESC_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 1
        assert menus[0].menu_food == "돈까스"
        db_session.close()

    def test_side_dishes_duplicate_in_desc_preserved(self):
        db_session = _make_session()
        response = FakeResponse(SIDE_DISCH_DUPLICATE_HTML)
        day = datetime(2026, 9, 14)
        asyncio.run(get_menu_data(db_session, 11, response, day))

        menus = _get_all_menus(db_session)
        assert len(menus) == 1
        assert menus[0].menu_food == "비빔밥, 김치, 김치"
        db_session.close()

    def test_replaces_existing_data_for_same_date(self):
        db_session = _make_session()
        day = datetime(2026, 9, 14)

        response1 = FakeResponse(NORMAL_HTML)
        asyncio.run(get_menu_data(db_session, 11, response1, day))
        count_before = len(_get_all_menus(db_session))

        response2 = FakeResponse(NORMAL_HTML)
        asyncio.run(get_menu_data(db_session, 11, response2, day))
        count_after = len(_get_all_menus(db_session))

        assert count_before == count_after
        db_session.close()


class TestMenuImages:
    @staticmethod
    def _images(html):
        db_session = _make_session()
        asyncio.run(get_menu_data(db_session, 11, FakeResponse(html), datetime(2026, 9, 14)))
        images = {(m.time_type, m.menu_food): m.image_url for m in _get_all_menus(db_session)}
        db_session.close()
        return images

    def test_stores_absolute_url_despite_name_punctuation(self):
        html = _weekly_html({"중식": _same_every_day(_item("마라탕 (Mala Tang)", desc="쌀밥/김치"))})
        html += _daily_html({"중식": _card("마라탕 Mala Tang ", "/uploads/facilities/a.jpg", "쌀밥/김치")})
        assert self._images(html) == {
            ("중식", "마라탕 (Mala Tang), 쌀밥, 김치"): "https://life.hanyang.ac.kr/uploads/facilities/a.jpg",
        }

    def test_missing_photo_or_card_is_null(self):
        html = _weekly_html({"중식": _same_every_day(_item("비빔밥") + _item("돈까스"))})
        html += _daily_html({"중식": _card("비빔밥", None)})
        assert self._images(html) == {("중식", "비빔밥"): None, ("중식", "돈까스"): None}

    def test_same_name_is_told_apart_by_side_dishes_and_meal(self):
        html = _weekly_html({
            "중식": _same_every_day(_item("잔치국수", desc="단무지") + _item("잔치국수", desc="강정/단무지")),
            "석식": _same_every_day(_item("잔치국수", desc="단무지")),
        })
        html += _daily_html({
            "중식": _card("잔치국수", "/a.jpg", "단무지") + _card("잔치국수", "/b.jpg", "강정/단무지"),
            "석식": _card("잔치국수", "/c.jpg", "단무지"),
        })
        base = "https://life.hanyang.ac.kr"
        assert self._images(html) == {
            ("중식", "잔치국수, 단무지"): f"{base}/a.jpg",
            ("중식", "잔치국수, 강정, 단무지"): f"{base}/b.jpg",
            ("석식", "잔치국수, 단무지"): f"{base}/c.jpg",
        }

    def test_unusable_sources_are_null(self):
        for src in ["", "data:image/png;base64,AAAA", "/" + "a" * 500]:
            html = _weekly_html({"중식": _same_every_day(_item("비빔밥"))})
            html += _daily_html({"중식": _card("비빔밥", src)})
            assert self._images(html) == {("중식", "비빔밥"): None}

    def test_photo_added_later_is_picked_up(self):
        db_session = _make_session()
        weekly = _weekly_html({"중식": _same_every_day(_item("비빔밥"))})
        for src in [None, "/a.jpg"]:
            html = weekly + _daily_html({"중식": _card("비빔밥", src)})
            asyncio.run(get_menu_data(db_session, 11, FakeResponse(html), datetime(2026, 9, 14)))
        menus = _get_all_menus(db_session)
        assert [m.image_url for m in menus] == ["https://life.hanyang.ac.kr/a.jpg"]
        db_session.close()


def _make_session_with_restaurants(restaurants):
    engine = create_engine("sqlite://")
    BaseModel.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.execute(Campus.__table__.insert(), [
        dict(campus_id=1, campus_name="서울"),
        dict(campus_id=2, campus_name="ERICA"),
    ])
    session.execute(Restaurant.__table__.insert(), restaurants)
    session.commit()
    return session


class TestExecuteScriptUrlHandling:
    def test_skips_restaurants_with_null_url(self):
        db_session = _make_session_with_restaurants([
            dict(restaurant_id=11, restaurant_name="교직원식당", campus_id=2,
                 latitude=0, longitude=0,
                 url="https://life.hanyang.ac.kr/theme/pages/facilities/detail.php?id=2"),
            dict(restaurant_id=14, restaurant_name="푸드코트", campus_id=2,
                 latitude=0, longitude=0, url=None),
        ])
        mock_response = MagicMock()
        mock_response.text = NORMAL_HTML
        mock_response.raise_for_status = MagicMock()

        with patch("main.requests.Session") as MockSession, \
             patch("main.get_menu_data", new_callable=AsyncMock) as mock_get_menu, \
             patch("main.delete_duplicate", new_callable=AsyncMock):
            mock_session_instance = MagicMock()
            mock_session_instance.get.return_value = mock_response
            mock_session_instance.__enter__ = MagicMock(return_value=mock_session_instance)
            mock_session_instance.__exit__ = MagicMock(return_value=False)
            MockSession.return_value = mock_session_instance

            asyncio.run(execute_script(db_session))

            requested_urls = [
                call.args[0] for call in mock_session_instance.get.call_args_list
            ]
            for url in requested_urls:
                assert "id=2" in url
            for call_args in mock_get_menu.call_args_list:
                assert call_args.args[1] == 11
        db_session.close()

    def test_isolates_http_errors_per_restaurant_day(self):
        db_session = _make_session_with_restaurants([
            dict(restaurant_id=11, restaurant_name="교직원식당", campus_id=2,
                 latitude=0, longitude=0,
                 url="https://life.hanyang.ac.kr/theme/pages/facilities/detail.php?id=2"),
            dict(restaurant_id=12, restaurant_name="학생식당", campus_id=2,
                 latitude=0, longitude=0,
                 url="https://life.hanyang.ac.kr/theme/pages/facilities/detail.php?id=1"),
        ])
        mock_ok_response = MagicMock()
        mock_ok_response.text = NORMAL_HTML
        mock_ok_response.raise_for_status = MagicMock()

        call_count = 0

        def side_effect(url, **kwargs):
            nonlocal call_count
            call_count += 1
            if "id=1" in url:
                raise ConnectionError("connection refused")
            return mock_ok_response

        with patch("main.requests.Session") as MockSession, \
             patch("main.get_menu_data", new_callable=AsyncMock) as mock_get_menu, \
             patch("main.delete_duplicate", new_callable=AsyncMock):
            mock_session_instance = MagicMock()
            mock_session_instance.get.side_effect = side_effect
            mock_session_instance.__enter__ = MagicMock(return_value=mock_session_instance)
            mock_session_instance.__exit__ = MagicMock(return_value=False)
            MockSession.return_value = mock_session_instance

            asyncio.run(execute_script(db_session))

            assert call_count > 0
            for call_args in mock_get_menu.call_args_list:
                assert call_args.args[1] == 11
        db_session.close()

    def test_build_request_url_with_life_hanyang_domain(self):
        url = build_request_url(
            "https://life.hanyang.ac.kr/theme/pages/facilities/detail.php?id=2",
            datetime(2026, 9, 14),
        )
        assert url.startswith("https://life.hanyang.ac.kr/")
        assert "id=2" in url
        assert "date=2026-09-14" in url
        assert url.count("?") == 1
