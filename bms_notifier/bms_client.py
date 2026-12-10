"""BookMyShow API client for showtimes, theatre discovery, and seat layouts."""

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .models import CatInfo, DateInfo, SeatInfo, SeatLayout, ShowInfo

try:
    import requests as _requests
except ImportError:  # pragma: no cover
    _requests = None


SHOWTIMES_API_URL = (
    "https://in.bookmyshow.com/api/movies-data/v4/"
    "showtimes-by-event/primary-dynamic"
)

DEFAULT_SEAT_API_ENDPOINTS = [
    "https://in.bookmyshow.com/api/movies-data/v4/seat-layout",
    "https://in.bookmyshow.com/serv/getData?cmd=GETSEATLAYOUT",
]

AVAIL_STATUS_MAP = {
    "0": ("SOLD OUT", "🔴"),
    "1": ("ALMOST FULL", "🟡"),
    "2": ("FILLING FAST", "🟠"),
    "3": ("AVAILABLE", "🟢"),
}

DATE_STYLE_MAP = {
    "date-selected": "BOOKABLE",
    "date-disabled": "NOT_OPEN",
    "date-default": "AVAILABLE",
}

TIME_PERIODS = {
    "morning": (600, 1200),
    "afternoon": (1200, 1600),
    "evening": (1600, 1900),
    "night": (1900, 2400),
}

REGION_MAP = {
    "chennai": ("CHEN", "chennai", "13.056", "80.206", "tf3"),
    "mumbai": ("MUMBAI", "mumbai", "19.076", "72.878", "te7"),
    "delhi-ncr": ("NCR", "delhi-ncr", "28.613", "77.209", "ttn"),
    "delhi": ("NCR", "delhi-ncr", "28.613", "77.209", "ttn"),
    "ncr": ("NCR", "delhi-ncr", "28.613", "77.209", "ttn"),
    "bengaluru": ("BANG", "bengaluru", "12.972", "77.594", "tdr"),
    "bangalore": ("BANG", "bengaluru", "12.972", "77.594", "tdr"),
    "hyderabad": ("HYD", "hyderabad", "17.385", "78.487", "tep"),
    "hyd": ("HYD", "hyderabad", "17.385", "78.487", "tep"),
    "kolkata": ("KOLK", "kolkata", "22.573", "88.364", "tun"),
    "pune": ("PUNE", "pune", "18.520", "73.856", "te2"),
    "kochi": ("KOCH", "kochi", "9.932", "76.267", "t9z"),
    "ahmedabad": ("AHD", "ahmedabad", "23.022", "72.571", "teq"),
    "chandigarh": ("CHD", "chandigarh", "30.733", "76.779", "ttr"),
    "jaipur": ("JAIP", "jaipur", "26.912", "75.787", "tsm"),
    "lucknow": ("LUCK", "lucknow", "26.846", "80.946", "tu3"),
    "coimbatore": ("COIM", "coimbatore", "11.016", "76.955", "t9x"),
    "madurai": ("MADU", "madurai", "9.925", "78.119", "t9w"),
    "trichy": ("TRIC", "trichy", "10.790", "78.704", "td0"),
    "visakhapatnam": ("VIZA", "visakhapatnam", "17.686", "83.218", "tfp"),
    "vizag": ("VIZA", "visakhapatnam", "17.686", "83.218", "tfp"),
    "vijayawada": ("VIJA", "vijayawada", "16.506", "80.648", "tfc"),
    "trivandrum": ("TRIV", "trivandrum", "8.524", "76.936", "t9k"),
    "thiruvananthapuram": ("TRIV", "trivandrum", "8.524", "76.936", "t9k"),
    "surat": ("SURT", "surat", "21.170", "72.831", "te4"),
    "nagpur": ("NAGP", "nagpur", "21.145", "79.088", "tgh"),
    "indore": ("IND", "indore", "22.719", "75.857", "teg"),
    "bhopal": ("BHOP", "bhopal", "23.259", "77.412", "ts2"),
}


@dataclass
class HttpResponse:
    status_code: int
    text: str

    def json(self) -> dict:
        return json.loads(self.text)


def http_request(
    method: str,
    url: str,
    headers: dict | None = None,
    params: dict | None = None,
    json_body: dict | None = None,
    timeout: int = 15,
) -> HttpResponse:
    """Perform an HTTP request using `requests` if available, else stdlib urllib."""
    if _requests is not None:
        resp = _requests.request(
            method=method.upper(),
            url=url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=timeout,
        )
        return HttpResponse(status_code=resp.status_code, text=resp.text)

    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(params)}"

    req_headers = dict(headers or {})
    data_bytes = None
    if json_body is not None:
        data_bytes = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(
        url, data=data_bytes, headers=req_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return HttpResponse(
                status_code=resp.status, text=raw.decode("utf-8", errors="replace")
            )
    except urllib.error.HTTPError as e:
        raw = e.read()
        return HttpResponse(
            status_code=e.code, text=raw.decode("utf-8", errors="replace")
        )


def parse_bms_url(url: str) -> dict:
    """Extract movie and optional show identifiers from a BookMyShow URL."""
    result = {
        "event_code": None,
        "date_code": None,
        "region_slug": None,
        "movie_slug": None,
        "venue_code": None,
        "session_id": None,
    }
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
        if parsed.scheme not in ("http", "https") or parsed.hostname not in (
            "in.bookmyshow.com", "bookmyshow.com", "www.bookmyshow.com"
        ):
            return result
    except ValueError:
        return result

    parts = [part.lower() for part in parsed.path.split("/") if part]
    params = {
        key.lower(): value
        for key, value in urllib.parse.parse_qsl(parsed.query)
        + urllib.parse.parse_qsl(parsed.fragment.lstrip("?"))
    }
    event_code = next((p for p in parts if re.fullmatch(r"et\d{6,}", p)), None)
    date_code = next((p for p in parts if re.fullmatch(r"\d{8}", p)), None)
    region = movie = None
    venue = params.get("venue") or params.get("venuecode") or params.get("cid", "")
    session = params.get("session") or params.get("sessionid") or params.get("sid", "")

    if len(parts) == 7 and parts[0] == "movies" and parts[2] == "seat-layout":
        _, region, _, event_code, venue, session, date_code = parts
    elif len(parts) >= 3 and parts[0] == "movies":
        region = parts[1]
        if parts[2] not in ("buytickets", event_code):
            movie = parts[2]
    elif len(parts) >= 4 and parts[1] == "movies":
        region, movie = parts[0], parts[2]
    elif len(parts) >= 3 and parts[0] == "buytickets":
        legacy = re.fullmatch(r"movie-([a-z0-9-]+)-(et\d{6,})-mt", parts[2])
        if legacy:
            region, event_code = legacy.groups()
            movie = parts[1].removesuffix("-" + region)
    elif parts and parts[0] not in ("seatlayout", "seat-layout", "booking"):
        return result

    region = region or params.get("regionslug") or params.get("regioncode") or ""
    event_code = event_code or params.get("eventcode", "")
    date_code = date_code or params.get("datecode", "")
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", region, re.I):
        result["region_slug"] = region.lower()
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", movie or "", re.I):
        result["movie_slug"] = movie
    if re.fullmatch(r"ET\d{6,}", event_code, re.I):
        result["event_code"] = event_code.upper()
    if re.fullmatch(r"\d{8}", date_code):
        result["date_code"] = date_code
    if re.fullmatch(r"[a-z0-9]+", venue, re.I):
        result["venue_code"] = venue.upper()
    if re.fullmatch(r"[a-z0-9_-]+", session, re.I):
        result["session_id"] = session
    return result


def resolve_region(slug: str | None) -> tuple[str, str, str, str, str]:
    key = (slug or "").lower().strip()
    if key in REGION_MAP:
        return REGION_MAP[key]
    return (key.upper()[:6] or "CHEN", key or "chennai", "0", "0", "")


def build_bms_headers(
    event_code: str,
    region_code: str,
    region_slug: str,
    lat: str,
    lon: str,
    geohash: str,
    cookie: str = "",
) -> dict:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/145.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": (
            f"https://in.bookmyshow.com/movies/"
            f"{region_slug}/buytickets/{event_code}/"
        ),
        "Origin": "https://in.bookmyshow.com",
        "sec-ch-ua": '"Chromium";v="145", "Not:A-Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "x-app-code": "WEB",
        "x-region-code": region_code,
        "x-region-slug": region_slug,
        "x-geohash": geohash,
        "x-latitude": lat,
        "x-longitude": lon,
        "x-location-selection": "manual",
        "x-lsid": "",
    }
    if cookie.strip():
        headers["Cookie"] = cookie.strip()
    return headers


def build_booking_url(
    bms_url: str, date_code: str = "", venue_code: str = "", session_id: str = ""
) -> str:
    parsed = parse_bms_url(bms_url)
    event_code = parsed.get("event_code")
    region_slug = parsed.get("region_slug")
    movie_slug = parsed.get("movie_slug")
    if event_code and region_slug and parsed["venue_code"] and parsed["session_id"] and parsed["date_code"] and not movie_slug:
        venue, session, date = parsed["venue_code"], parsed["session_id"], parsed["date_code"]
        return f"https://in.bookmyshow.com/movies/{region_slug}/seat-layout/{event_code}/{venue}/{session}/{date}"
    if event_code and region_slug:
        base = (
            f"https://in.bookmyshow.com/movies/{region_slug}"
            + (f"/{movie_slug}" if movie_slug else "")
            + f"/buytickets/{event_code}"
        )
        if date_code:
            base = f"{base}/{date_code}"
        if venue_code and session_id:
            return f"{base}#venue={venue_code}&session={session_id}"
        return base
    return bms_url


def fetch_bms_showtimes(
    event_code: str,
    date_code: str,
    region_code: str,
    region_slug: str,
    lat: str,
    lon: str,
    geohash: str,
    cookie: str = "",
) -> tuple[dict | None, str]:
    """Fetch BMS showtimes JSON. Returns (data_dict_or_None, error_message)."""
    headers = build_bms_headers(
        event_code, region_code, region_slug, lat, lon, geohash, cookie=cookie
    )
    params = {
        "eventCode": event_code,
        "dateCode": date_code or "",
        "isDesktop": "true",
        "regionCode": region_code,
        "xLocationShared": "false",
        "memberId": "",
        "lsId": "",
        "subCode": "",
        "lat": lat,
        "lon": lon,
    }
    try:
        resp = http_request(
            "GET", SHOWTIMES_API_URL, headers=headers, params=params, timeout=15
        )
        if resp.status_code == 200:
            try:
                return resp.json(), ""
            except json.JSONDecodeError as e:
                return None, f"Invalid JSON from BMS showtimes API: {e}"
        return None, f"BMS showtimes API returned HTTP {resp.status_code}"
    except Exception as e:
        return None, f"BMS request failed: {e}"


# ── Showtimes & Metadata Parsers ──────────────────────────────────────
def parse_movie_info(data: dict) -> dict:
    info = {"name": "Unknown Movie", "language": ""}
    for w in data.get("data", {}).get("topStickyWidgets", []):
        if w.get("type") == "horizontal-text-list":
            for item in w.get("data", []):
                for row in item.get("leftText", {}).get("data", []):
                    for c in row.get("components", []):
                        if "•" in c.get("text", ""):
                            info["language"] = c["text"].strip()
    bs = data.get("data", {}).get("bottomSheetData", {})
    for w in bs.get("format-selector", {}).get("widgets", []):
        if w.get("type") == "vertical-text-list":
            for d in w.get("data", []):
                if d.get("styleId") == "bottomsheet-subtitle":
                    info["name"] = d.get("text", info["name"])
    return info


def parse_dates(data: dict) -> list[DateInfo]:
    dates = []
    for w in data.get("data", {}).get("topStickyWidgets", []):
        if w.get("type") != "horizontal-block-list":
            continue
        for item in w.get("data", []):
            texts = item.get("data", [])
            if len(texts) >= 3:
                style = item.get("styleId", "")
                dates.append(
                    DateInfo(
                        date_code=str(item.get("id", "")),
                        status=DATE_STYLE_MAP.get(style, "UNKNOWN"),
                    )
                )
    return dates


def parse_shows(data: dict) -> list[ShowInfo]:
    shows = []
    for w in data.get("data", {}).get("showtimeWidgets", []):
        if w.get("type") != "groupList":
            continue
        for g in w.get("data", []):
            if g.get("type") != "venueGroup":
                continue
            for card in g.get("data", []):
                if card.get("type") != "venue-card":
                    continue
                addl = card.get("additionalData", {})
                vname = addl.get("venueName", "Unknown")
                vcode = str(addl.get("venueCode", ""))

                for st in card.get("showtimes", []):
                    sa = st.get("additionalData", {})
                    date_code = str(
                        sa.get("showDateCode", "") or sa.get("dateCode", "")
                    ).strip()
                    if not date_code and re.match(
                        r"^\d{8}", str(sa.get("cutOffDateTime", ""))
                    ):
                        date_code = str(sa["cutOffDateTime"])[:8]

                    screen = st.get("screenName") or sa.get("screenName")
                    screen_number = st.get("screenNumber") or sa.get("screenNumber")
                    if not screen and re.fullmatch(r"[1-9]\d*|0[1-9]", str(screen_number)):
                        screen = f"Screen {screen_number}"
                    screen = screen or st.get("screenAttr") or sa.get("attributes")
                    show = ShowInfo(
                        venue_code=vcode,
                        venue_name=vname,
                        session_id=str(sa.get("sessionId", "")),
                        date_code=date_code,
                        time=str(st.get("title", "")),
                        time_code=str(sa.get("showTimeCode", "")),
                        screen_attr=screen.strip() if isinstance(screen, str) else "",
                    )
                    for cat in sa.get("categories", []):
                        ca = str(cat.get("availStatus", ""))
                        show.categories.append(
                            CatInfo(
                                name=str(cat.get("priceDesc", "")),
                                price=str(cat.get("curPrice", "0")),
                                status=ca,
                            )
                        )
                    shows.append(show)
    return shows


def _normalize_time_token(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().upper()).lstrip("0")


def filter_shows(
    shows: list[ShowInfo],
    theatre_filter: str = "",
    time_periods: str = "",
    date_codes: str = "",
    show_times: str = "",
    screens: str = "",
) -> list[ShowInfo]:
    result = []
    kws = (
        [k.strip().lower() for k in theatre_filter.split(",") if k.strip()]
        if theatre_filter
        else []
    )
    periods = (
        [p.strip().lower() for p in time_periods.split(",") if p.strip()]
        if time_periods
        else []
    )
    dates_set = (
        set(d.strip() for d in date_codes.split(",") if d.strip())
        if date_codes
        else set()
    )
    exact_times = (
        [_normalize_time_token(t) for t in show_times.split(",") if t.strip()]
        if show_times
        else []
    )

    screen_labels = {label.strip().casefold() for label in screens.split(",") if label.strip()}
    for s in shows:
        if screen_labels and s.screen_attr.strip().casefold() not in screen_labels:
            continue
        if kws:
            name_lower = s.venue_name.lower()
            code_lower = s.venue_code.lower()
            if not any(k in name_lower or k == code_lower for k in kws):
                continue

        if dates_set and s.date_code and s.date_code not in dates_set:
            continue

        if periods:
            try:
                tc = int(s.time_code)
            except ValueError:
                tc = 0
            matched = False
            for p in periods:
                if p in TIME_PERIODS:
                    lo, hi = TIME_PERIODS[p]
                    if lo <= tc < hi:
                        matched = True
                        break
            if not matched:
                continue

        if exact_times:
            norm_time = _normalize_time_token(s.time)
            if not any(
                et == norm_time or et in norm_time or et == s.time_code
                for et in exact_times
            ):
                continue

        result.append(s)
    return result


def discover_movie_shows(
    bms_url: str, dates_csv: str = "", cookie: str = "", *, focus_link: bool = False
) -> dict:
    """Query BMS for a movie URL and return movie info, dates, venues, and shows."""
    parsed = parse_bms_url(bms_url)
    event_code = parsed["event_code"]
    region_slug = parsed["region_slug"]
    url_date = parsed.get("date_code") or ""

    if not event_code or not region_slug:
        return {
            "ok": False,
            "error": "Paste a BookMyShow movie or show link with a city and a movie code (ET…).",
            "movie": {"name": "Unknown", "language": ""},
            "dates": [],
            "venues": [],
            "shows": [],
        }

    region_code, region_slug_r, lat, lon, geohash = resolve_region(region_slug)
    raw_dates = dates_csv.strip()
    linked_show = focus_link and bool(parsed["venue_code"] or parsed["session_id"])
    if linked_show and url_date:
        date_list = [url_date]
    elif raw_dates:
        date_list = list(dict.fromkeys(d.strip() for d in raw_dates.split(",") if d.strip()))
    elif url_date:
        date_list = [url_date]
    else:
        date_list = [""]

    all_shows: list[ShowInfo] = []
    seen_show_keys: set[tuple[str, str, str]] = set()
    all_dates: list[DateInfo] = []
    seen_dates: set[str] = set()
    movie_info = {"name": "Unknown Movie", "language": ""}
    errors: list[str] = []

    for dc in date_list:
        data, err = fetch_bms_showtimes(
            event_code, dc, region_code, region_slug_r, lat, lon, geohash, cookie=cookie
        )
        if not data:
            if err:
                errors.append(err)
                if "HTTP 429" in err or "HTTP 403" in err:
                    break
            continue

        if movie_info["name"] == "Unknown Movie":
            movie_info = parse_movie_info(data)

        for d in parse_dates(data):
            if d.date_code and d.date_code not in seen_dates:
                seen_dates.add(d.date_code)
                all_dates.append(d)

        for s in parse_shows(data):
            if dc and not s.date_code:
                s.date_code = dc
            skey = (s.venue_code, s.session_id, s.date_code)
            if not s.session_id or skey not in seen_show_keys:
                seen_show_keys.add(skey)
                all_shows.append(s)

    if linked_show:
        venue_code = (parsed["venue_code"] or "").lower()
        session_id = parsed["session_id"]
        all_shows = [
            show for show in all_shows
            if (not venue_code or show.venue_code.lower() == venue_code)
            and (not session_id or show.session_id == session_id)
            and (not url_date or show.date_code == url_date)
        ]
        if not all_shows and not errors:
            return {
                "ok": False,
                "error": "The linked show is unavailable for the returned dates.",
                "movie": movie_info,
                "dates": [],
                "venues": [],
                "shows": [],
            }

    venues_map: dict[str, str] = {}
    for s in all_shows:
        if s.venue_code and s.venue_name and s.venue_name != "Unknown":
            venues_map[s.venue_code] = s.venue_name

    venues = [
        {"venue_code": vc, "venue_name": vn}
        for vc, vn in sorted(venues_map.items(), key=lambda x: x[1].lower())
    ]

    return {
        "ok": bool(all_shows or not errors or (all_dates and not linked_show)),
        "error": "; ".join(errors) if not all_shows and (not all_dates or linked_show) else "",
        "warnings": errors if all_shows or all_dates else [],
        "movie": movie_info,
        "event_code": event_code,
        "region_code": region_code,
        "dates": [{"date_code": d.date_code, "status": d.status} for d in all_dates],
        "venues": venues,
        "shows": all_shows,
    }


# ── Seat Layout Normalization & Parsers ───────────────────────────────
def normalize_seat_status(raw_status) -> str:
    """Keep explicit seat statuses distinct from ambiguous unavailable states."""
    if isinstance(raw_status, bool):
        return "AVAILABLE" if raw_status else "UNAVAILABLE"
    val = str(raw_status).strip().upper()
    if val in ("0", "A", "AVAIL", "AVAILABLE", "OPEN", "FREE"):
        return "AVAILABLE"
    if val in ("1", "B", "S", "BOOKED", "SOLD", "RESERVED", "OCCUPIED"):
        return "BOOKED"
    if val in ("2", "L", "LOCKED", "HELD", "HOLD", "IN_CART"):
        return "LOCKED"
    if val in ("BLOCKED", "HOUSE"):
        return "BLOCKED"
    if val in ("3", "4", "X", "H", "UNAVAILABLE", "DISABLED"):
        return "UNAVAILABLE"
    return "UNKNOWN"


def _extract_seat_number(seat_id: str, raw_num: str) -> str:
    num = str(raw_num or "").strip()
    if num:
        return num
    m = re.search(r"(\d+)$", seat_id)
    return m.group(1) if m else seat_id


def parse_seat_layout_payload(
    payload: dict | str,
    venue_code: str = "",
    venue_name: str = "",
    session_id: str = "",
    date_code: str = "",
    show_time: str = "",
    source: str = "api",
) -> SeatLayout:
    """Parse BMS seat layout JSON (supports colAreas, sections/rows, or strData)."""
    layout = SeatLayout(
        venue_code=venue_code,
        venue_name=venue_name,
        session_id=session_id,
        date_code=date_code,
        show_time=show_time,
        source=source,
    )

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            _parse_strdata_layout(payload, layout)
            if not layout.rows:
                layout.error = "Could not parse seat layout text payload."
            return layout

    if not isinstance(payload, dict):
        layout.error = "Empty or non-object seat layout payload."
        return layout

    # Unwrap common envelopes: {"data": {...}} or {"seatLayout": {...}}
    root = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    sl = (
        root.get("seatLayout")
        if isinstance(root.get("seatLayout"), dict)
        else root
    )

    # Format 1: colAreas.objArea[].objRow[].objSeat[]
    col_areas = sl.get("colAreas") or root.get("colAreas")
    if isinstance(col_areas, dict) and isinstance(col_areas.get("objArea"), list):
        for area in col_areas["objArea"]:
            cat_name = str(area.get("AreaDesc") or area.get("AreaCode") or "")
            cat_price = str(area.get("AreaPrice") or "")
            for row_obj in area.get("objRow", []) or []:
                row_id = str(
                    row_obj.get("PhyRowId")
                    or row_obj.get("rowName")
                    or row_obj.get("GridRowId")
                    or ""
                ).strip().upper()
                if not row_id:
                    continue
                seats_list = layout.rows.setdefault(row_id, [])
                for idx, seat_obj in enumerate(row_obj.get("objSeat", []) or [], start=1):
                    raw_num = str(
                        seat_obj.get("seatNumber")
                        or seat_obj.get("SeatNum")
                        or ""
                    ).strip()
                    disp = str(
                        seat_obj.get("displaySeatNumber")
                        or seat_obj.get("SeatName")
                        or (f"{row_id}{raw_num}" if raw_num else f"{row_id}{idx}")
                    ).strip().upper()
                    grid_num = int(
                        seat_obj.get("GridSeatNum")
                        or seat_obj.get("gridSeatNum")
                        or idx
                    )
                    raw_status = (
                        seat_obj.get("SeatStatus")
                        if "SeatStatus" in seat_obj
                        else seat_obj.get("seatStatus", seat_obj.get("status"))
                    )
                    seats_list.append(
                        SeatInfo(
                            seat_id=disp,
                            row=row_id,
                            number=_extract_seat_number(disp, raw_num),
                            grid_num=grid_num,
                            category=cat_name,
                            price=cat_price,
                            status=normalize_seat_status(raw_status),
                        )
                    )

    # Format 2: sections[] / areas[] / rows[]
    if not layout.rows:
        sections = (
            sl.get("sections")
            or sl.get("areas")
            or root.get("sections")
            or root.get("areas")
            or []
        )
        if not sections and isinstance(sl.get("rows"), list):
            sections = [{"rows": sl["rows"]}]
        if isinstance(sections, list):
            for sec in sections:
                cat_name = str(sec.get("name") or sec.get("category") or "")
                cat_price = str(sec.get("price") or "")
                for row_obj in sec.get("rows", []) or []:
                    row_id = str(
                        row_obj.get("row")
                        or row_obj.get("rowName")
                        or row_obj.get("phyRowId")
                        or row_obj.get("id")
                        or ""
                    ).strip().upper()
                    if not row_id:
                        continue
                    seats_list = layout.rows.setdefault(row_id, [])
                    for idx, seat_obj in enumerate(
                        row_obj.get("seats", []) or [], start=1
                    ):
                        raw_num = str(
                            seat_obj.get("number")
                            or seat_obj.get("seatNumber")
                            or ""
                        ).strip()
                        disp = str(
                            seat_obj.get("seatId")
                            or seat_obj.get("displaySeatNumber")
                            or seat_obj.get("label")
                            or (f"{row_id}{raw_num}" if raw_num else f"{row_id}{idx}")
                        ).strip().upper()
                        grid_num = int(
                            seat_obj.get("gridNum")
                            or seat_obj.get("col")
                            or idx
                        )
                        raw_status = seat_obj.get(
                            "status",
                            seat_obj.get("seatStatus", seat_obj.get("available")),
                        )
                        seats_list.append(
                            SeatInfo(
                                seat_id=disp,
                                row=row_id,
                                number=_extract_seat_number(disp, raw_num),
                                grid_num=grid_num,
                                category=str(seat_obj.get("category") or cat_name),
                                price=str(seat_obj.get("price") or cat_price),
                                status=normalize_seat_status(raw_status),
                            )
                        )

    # Format 3: strData pipe-delimited string embedded in JSON
    if not layout.rows:
        str_data = sl.get("strData") or root.get("strData") or ""
        if isinstance(str_data, str) and str_data.strip():
            _parse_strdata_layout(str_data, layout)

    # Sort seats in each row by physical grid position
    for row_id, seats in layout.rows.items():
        seats.sort(key=lambda s: s.grid_num)

    if not layout.rows and not layout.error:
        layout.error = "No rows/seats found in seat layout response."
    return layout


def _parse_strdata_layout(raw: str, layout: SeatLayout) -> None:
    """Parse classic BMS pipe/colon-delimited strData row format."""
    # Example pattern: "A:1|0|A1,2|1|A2;B:1|0|B1" or newline-separated rows
    for line in re.split(r"[;\n]+", raw.strip()):
        if ":" not in line:
            continue
        row_part, seats_part = line.split(":", 1)
        row_id = row_part.strip().upper()
        if not row_id or len(row_id) > 5:
            continue
        seats_list = layout.rows.setdefault(row_id, [])
        for idx, token in enumerate(seats_part.split(","), start=1):
            parts = [p.strip() for p in token.split("|")]
            if len(parts) < 2:
                continue
            grid_num = int(parts[0]) if parts[0].isdigit() else idx
            status = normalize_seat_status(parts[1])
            seat_id = (parts[2] if len(parts) >= 3 and parts[2] else f"{row_id}{idx}").upper()
            seats_list.append(
                SeatInfo(
                    seat_id=seat_id,
                    row=row_id,
                    number=_extract_seat_number(seat_id, str(idx)),
                    grid_num=grid_num,
                    status=status,
                )
            )


def fetch_seat_layout_api(
    bms_url: str,
    venue_code: str,
    session_id: str,
    venue_name: str = "",
    date_code: str = "",
    show_time: str = "",
    cookie: str = "",
    seat_api_url: str = "",
) -> SeatLayout:
    """Attempt to fetch seat layout from BMS API endpoints via HTTP."""
    parsed = parse_bms_url(bms_url)
    event_code = parsed.get("event_code") or ""
    region_slug = parsed.get("region_slug") or "chennai"
    region_code, region_slug_r, lat, lon, geohash = resolve_region(region_slug)
    headers = build_bms_headers(
        event_code, region_code, region_slug_r, lat, lon, geohash, cookie=cookie
    )

    endpoints = []
    if seat_api_url.strip():
        custom = seat_api_url.strip().format(
            event_code=event_code,
            venue_code=venue_code,
            session_id=session_id,
            date_code=date_code,
            region_code=region_code,
        )
        endpoints.append(custom)
    endpoints.extend(DEFAULT_SEAT_API_ENDPOINTS)

    last_error = ""
    for ep in endpoints:
        params = {
            "venueCode": venue_code,
            "sessionId": session_id,
            "eventCode": event_code,
            "dateCode": date_code,
            "regionCode": region_code,
        }
        try:
            resp = http_request("GET", ep, headers=headers, params=params, timeout=15)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    layout = parse_seat_layout_payload(
                        data,
                        venue_code=venue_code,
                        venue_name=venue_name,
                        session_id=session_id,
                        date_code=date_code,
                        show_time=show_time,
                        source="api",
                    )
                    if layout.rows:
                        return layout
                    last_error = layout.error or "Seat layout JSON contained no seats."
                except json.JSONDecodeError:
                    if "<html" in resp.text.lower() or "cloudflare" in resp.text.lower():
                        last_error = "Blocked by anti-bot challenge (HTML returned)."
                        break
                    else:
                        last_error = "Non-JSON response from BMS seat endpoint."
            else:
                last_error = f"HTTP {resp.status_code} from {ep}"
                if resp.status_code in (403, 429):
                    break
        except Exception as e:
            last_error = f"Seat layout request failed: {e}"

    return SeatLayout(
        venue_code=venue_code,
        venue_name=venue_name,
        session_id=session_id,
        date_code=date_code,
        show_time=show_time,
        source="api",
        error=last_error or "Unable to fetch seat layout via API.",
    )


def fetch_seat_layout_browser(
    bms_url: str,
    venue_code: str,
    session_id: str,
    venue_name: str = "",
    date_code: str = "",
    show_time: str = "",
) -> SeatLayout:
    """Optional Playwright browser fallback to intercept BMS seat layout XHR."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return SeatLayout(
            venue_code=venue_code,
            venue_name=venue_name,
            session_id=session_id,
            date_code=date_code,
            show_time=show_time,
            source="browser",
            error=(
                "Playwright is not installed. Run `pip install playwright` and "
                "`playwright install chromium`, or provide BMS Cookie / Seat API URL in Settings."
            ),
        )

    captured_payloads: list[dict] = []
    target_url = build_booking_url(bms_url, date_code=date_code)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/145.0.0.0 Safari/537.36"
                )
            )
            page = context.new_page()

            def on_response(response):
                u = response.url.lower()
                if any(k in u for k in ("seat", "layout", "getseat", "dotrans")):
                    try:
                        data = response.json()
                        if isinstance(data, dict):
                            captured_payloads.append(data)
                    except Exception:
                        pass

            page.on("response", on_response)
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            # Try clicking the matching showtime element if visible
            if show_time:
                locator = page.get_by_text(show_time, exact=False).first
                if locator.count() > 0:
                    locator.click(timeout=5000)
                    page.wait_for_timeout(3500)
            browser.close()
    except Exception as e:
        return SeatLayout(
            venue_code=venue_code,
            venue_name=venue_name,
            session_id=session_id,
            date_code=date_code,
            show_time=show_time,
            source="browser",
            error=f"Browser seat layout fetch failed: {e}",
        )

    for payload in captured_payloads:
        layout = parse_seat_layout_payload(
            payload,
            venue_code=venue_code,
            venue_name=venue_name,
            session_id=session_id,
            date_code=date_code,
            show_time=show_time,
            source="browser",
        )
        if layout.rows:
            return layout

    return SeatLayout(
        venue_code=venue_code,
        venue_name=venue_name,
        session_id=session_id,
        date_code=date_code,
        show_time=show_time,
        source="browser",
        error="Browser opened page but no seat layout JSON was captured.",
    )


def fetch_seat_layout(
    bms_url: str,
    venue_code: str,
    session_id: str,
    venue_name: str = "",
    date_code: str = "",
    show_time: str = "",
    mode: str = "auto",
    cookie: str = "",
    seat_api_url: str = "",
) -> SeatLayout:
    """Fetch seat layout using configured mode: 'api', 'browser', or 'auto'."""
    mode = (mode or "auto").lower().strip()
    if mode == "browser":
        return fetch_seat_layout_browser(
            bms_url, venue_code, session_id, venue_name, date_code, show_time
        )

    api_layout = fetch_seat_layout_api(
        bms_url,
        venue_code,
        session_id,
        venue_name=venue_name,
        date_code=date_code,
        show_time=show_time,
        cookie=cookie,
        seat_api_url=seat_api_url,
    )
    if api_layout.rows or mode == "api":
        return api_layout

    # Auto mode falls back to browser if Playwright is installed
    browser_layout = fetch_seat_layout_browser(
        bms_url, venue_code, session_id, venue_name, date_code, show_time
    )
    if browser_layout.rows:
        return browser_layout

    # Return combined informative error
    return SeatLayout(
        venue_code=venue_code,
        venue_name=venue_name,
        session_id=session_id,
        date_code=date_code,
        show_time=show_time,
        source="auto",
        error=f"API: {api_layout.error} | Browser fallback: {browser_layout.error}",
    )
