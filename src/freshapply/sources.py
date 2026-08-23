from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .config import SourceConfig
from .models import FetchContext, JobPosting, SourceFetchResult, parse_datetime, plain_text
from .normalization import hydrate_posting, is_target_vietnam_location, match_text


class SourceError(RuntimeError):
    pass


def _open_request(request: Request, timeout: int):
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return urlopen(request, timeout=timeout)
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = min(30.0, max(0.0, float(retry_after)))
            except (TypeError, ValueError):
                delay = float(2 ** attempt)
            time.sleep(delay)
        except URLError as exc:
            last_error = exc
            if attempt == 2:
                break
            time.sleep(float(2 ** attempt))
    raise SourceError(f"Request failed after retries: {last_error}") from last_error


def _request_json(
    url: str,
    timeout: int,
    user_agent: str,
    *,
    payload: dict[str, Any] | None = None,
) -> Any:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json", "User-Agent": user_agent}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with _open_request(request, timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # urllib exposes several transport-specific errors
        raise SourceError(f"Could not fetch {url}: {exc}") from exc


def _get_json(url: str, timeout: int, user_agent: str) -> Any:
    return _request_json(url, timeout, user_agent)


def _post_json(url: str, payload: dict[str, Any], timeout: int, user_agent: str) -> Any:
    return _request_json(url, timeout, user_agent, payload=payload)


def _get_text(url: str, timeout: int, user_agent: str) -> str:
    request = Request(
        url,
        headers={
            "Accept": "text/html,application/xml,text/xml;q=0.9,*/*;q=0.8",
            "User-Agent": user_agent,
        },
    )
    try:
        with _open_request(request, timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace")
    except Exception as exc:
        raise SourceError(f"Could not fetch {url}: {exc}") from exc


class _JsonLdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._inside = False
        self._parts: list[str] = []
        self.documents: list[Any] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): (value or "") for key, value in attrs}
        if tag.lower() == "script" and "ld+json" in attributes.get("type", "").lower():
            self._inside = True
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._inside:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "script" or not self._inside:
            return
        self._inside = False
        try:
            self.documents.append(json.loads("".join(self._parts).strip()))
        except (json.JSONDecodeError, TypeError):
            pass


def _walk_json(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _json_ld_objects(html: str, schema_type: str) -> list[dict[str, Any]]:
    parser = _JsonLdParser()
    parser.feed(html)
    expected = schema_type.lower()
    matches = []
    for document in parser.documents:
        for item in _walk_json(document):
            types = item.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if any(str(value).lower() == expected for value in types):
                matches.append(item)
    return matches


def _schema_location(value: Any) -> str:
    locations = value if isinstance(value, list) else [value]
    rendered: list[str] = []
    for location in locations:
        if isinstance(location, str):
            rendered.append(location)
            continue
        if not isinstance(location, dict):
            continue
        address = location.get("address", location)
        if isinstance(address, str):
            rendered.append(address)
            continue
        if isinstance(address, dict):
            country = address.get("addressCountry")
            if isinstance(country, dict):
                country = country.get("name")
            parts = [
                address.get("addressLocality"),
                address.get("addressRegion"),
                country,
            ]
            rendered.append(", ".join(str(part) for part in parts if part))
    return " / ".join(dict.fromkeys(filter(None, rendered)))


def _schema_salary(item: dict[str, Any]) -> tuple[float | None, float | None, str | None]:
    salary = item.get("baseSalary") or {}
    if not isinstance(salary, dict):
        return None, None, None
    currency = salary.get("currency")
    value = salary.get("value") or {}
    if isinstance(value, (int, float)):
        return float(value), float(value), str(currency) if currency else None
    if not isinstance(value, dict):
        return None, None, str(currency) if currency else None
    minimum = value.get("minValue")
    maximum = value.get("maxValue")
    return (
        float(minimum) if isinstance(minimum, (int, float)) else None,
        float(maximum) if isinstance(maximum, (int, float)) else None,
        str(currency) if currency else None,
    )


def _posting_from_schema(
    item: dict[str, Any], source: SourceConfig, fallback_url: str
) -> JobPosting:
    organization = item.get("hiringOrganization") or {}
    company = organization.get("name") if isinstance(organization, dict) else None
    url = str(item.get("url") or fallback_url)
    identifier = item.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value") or identifier.get("name")
    url_id = re.search(r"(\d+)(?:\D*)$", urlparse(url).path.rstrip("/"))
    if source.kind.lower() == "topdev" and url_id:
        external_id = url_id.group(1)
    else:
        external_id = str(identifier or urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])
    location = _schema_location(item.get("jobLocation"))
    if not location and str(item.get("jobLocationType", "")).upper() == "TELECOMMUTE":
        location = "Remote"
    salary_min, salary_max, currency = _schema_salary(item)
    return JobPosting(
        source=source.kind.lower(),
        board=source.board,
        external_id=external_id,
        company=plain_text(str(company or source.company)),
        title=plain_text(str(item.get("title") or "")),
        location=plain_text(location),
        description=plain_text(str(item.get("description") or "")),
        url=url,
        apply_url=url,
        source_published_at=parse_datetime(item.get("datePosted")),
        raw_published_at=str(item.get("datePosted") or "") or None,
        deadline_at=parse_datetime(item.get("validThrough")),
        employment_type=(
            ", ".join(item.get("employmentType"))
            if isinstance(item.get("employmentType"), list)
            else str(item.get("employmentType") or "") or None
        ),
        requisition_id=str(identifier or "") or None,
        published_at_confidence="high" if item.get("datePosted") else "unknown",
        salary_min=salary_min,
        salary_max=salary_max,
        salary_currency=currency,
        metadata={
            "employmentType": item.get("employmentType"),
            "validThrough": item.get("validThrough"),
            "schema_source": True,
        },
    )


def _greenhouse(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{source.board}/jobs?content=true"
    payload = _get_json(url, timeout, user_agent)
    jobs: list[JobPosting] = []
    for item in payload.get("jobs", []):
        location = item.get("location") or {}
        jobs.append(
            JobPosting(
                source="greenhouse",
                board=source.board,
                external_id=str(item["id"]),
                company=source.company,
                title=plain_text(item.get("title")),
                location=plain_text(location.get("name")),
                description=plain_text(item.get("content")),
                url=item.get("absolute_url") or "",
                apply_url=item.get("absolute_url"),
                source_published_at=parse_datetime(item.get("updated_at")),
                raw_updated_at=str(item.get("updated_at") or "") or None,
                published_at_confidence="medium" if item.get("updated_at") else "unknown",
                requisition_id=str(item.get("requisition_id") or item.get("id")),
                metadata={"departments": item.get("departments", [])},
            )
        )
    return jobs


def _lever(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    url = f"https://api.lever.co/v0/postings/{source.board}?mode=json"
    payload = _get_json(url, timeout, user_agent)
    jobs: list[JobPosting] = []
    for item in payload:
        categories = item.get("categories") or {}
        description = " ".join(
            filter(
                None,
                [
                    item.get("descriptionPlain"),
                    item.get("additionalPlain"),
                    *[entry.get("content", "") for entry in item.get("lists", [])],
                ],
            )
        )
        jobs.append(
            JobPosting(
                source="lever",
                board=source.board,
                external_id=str(item["id"]),
                company=source.company,
                title=plain_text(item.get("text")),
                location=plain_text(categories.get("location")),
                description=plain_text(description),
                url=item.get("hostedUrl") or item.get("applyUrl") or "",
                apply_url=item.get("applyUrl") or item.get("hostedUrl"),
                source_published_at=parse_datetime(item.get("createdAt")),
                raw_published_at=str(item.get("createdAt") or "") or None,
                published_at_confidence="high" if item.get("createdAt") else "unknown",
                employment_type=str(categories.get("commitment") or "") or None,
                requisition_id=str(item.get("id")),
                metadata={"categories": categories},
            )
        )
    return jobs


def _ashby(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{source.board}?includeCompensation=true"
    payload = _get_json(url, timeout, user_agent)
    jobs: list[JobPosting] = []
    for item in payload.get("jobs", []):
        compensation = item.get("compensation") or {}
        job_url = item.get("jobUrl") or item.get("applyUrl") or ""
        external_id = item.get("id")
        if not external_id and job_url:
            external_id = urlparse(job_url).path.rstrip("/").rsplit("/", 1)[-1]
        jobs.append(
            JobPosting(
                source="ashby",
                board=source.board,
                external_id=str(external_id or item["title"]),
                company=source.company,
                title=plain_text(item.get("title")),
                location=plain_text(item.get("location")),
                description=plain_text(
                    item.get("descriptionPlain") or item.get("descriptionHtml")
                ),
                url=job_url,
                apply_url=item.get("applyUrl") or item.get("jobUrl"),
                source_published_at=parse_datetime(
                    item.get("publishedAt") or item.get("publishedDate")
                ),
                raw_published_at=str(item.get("publishedAt") or item.get("publishedDate") or "") or None,
                deadline_at=parse_datetime(item.get("validThrough")),
                employment_type=str(item.get("employmentType") or "") or None,
                requisition_id=str(item.get("id") or external_id or "") or None,
                published_at_confidence="high" if (item.get("publishedAt") or item.get("publishedDate")) else "unknown",
                salary_min=compensation.get("minValue"),
                salary_max=compensation.get("maxValue"),
                salary_currency=compensation.get("currencyCode"),
                metadata={
                    "department": item.get("department"),
                    "team": item.get("team"),
                    "employmentType": item.get("employmentType"),
                },
            )
        )
    return jobs


def _workday_site(source: SourceConfig) -> tuple[str, str, str]:
    base_url = str(source.settings.get("base_url") or source.board).rstrip("/")
    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.netloc:
        raise SourceError(f"Workday board must be a public career-site URL: {base_url}")
    tenant = parsed.hostname.split(".", 1)[0] if parsed.hostname else ""
    segments = [segment for segment in parsed.path.split("/") if segment]
    if segments and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segments[0]):
        segments.pop(0)
    if not segments:
        raise SourceError(f"Could not determine Workday site from {base_url}")
    return f"{parsed.scheme}://{parsed.netloc}", tenant, segments[0]


def _workday(source: SourceConfig, timeout: int, user_agent: str) -> SourceFetchResult:
    origin, tenant, site = _workday_site(source)
    endpoint = f"{origin}/wday/cxs/{tenant}/{site}/jobs"
    max_jobs = max(1, int(source.settings.get("max_jobs", 500)))
    location_keywords = [str(value).casefold() for value in source.settings.get("location_keywords", [])]
    search_terms = source.settings.get("search_terms") or [
        source.settings.get("search_text") or "AI",
        "Machine Learning", "MLOps", "DevOps", "Python", "Software",
    ]
    summaries_by_path: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for search_text in search_terms:
        offset = 0
        while offset < max_jobs:
            payload = _post_json(
                endpoint,
                {"appliedFacets": {}, "limit": min(20, max_jobs - offset), "offset": offset, "searchText": str(search_text)},
                timeout,
                user_agent,
            )
            page = payload.get("jobPostings", [])
            for item in page:
                summaries_by_path[str(item.get("externalPath") or item.get("title"))] = item
            offset += len(page)
            if not page or offset >= int(payload.get("total", 0)):
                break

    jobs: list[JobPosting] = []
    detail_failures = 0
    for summary in summaries_by_path.values():
        bullet_fields = summary.get("bulletFields") or []
        location = plain_text(
            " / ".join(
                str(value) for value in [
                    summary.get("locationsText"), summary.get("location"), *bullet_fields
                ] if value
            )
        )
        location_match = any(keyword in location.casefold() for keyword in location_keywords)
        vietnam_city_match = (
            any("vietnam" in keyword or "viet nam" in keyword for keyword in location_keywords)
            and is_target_vietnam_location(location)
        )
        if location_keywords and not (location_match or vietnam_city_match):
            continue
        external_path = str(summary.get("externalPath") or "")
        try:
            detail = _get_json(f"{origin}/wday/cxs/{tenant}/{site}{external_path}", timeout, user_agent)
        except SourceError:
            detail_failures += 1
            continue
        info = detail.get("jobPostingInfo") or {}
        organization = detail.get("hiringOrganization") or {}
        external_id = info.get("jobReqId") or info.get("id") or external_path
        public_url = info.get("externalUrl") or f"{origin}/{site}{external_path}"
        jobs.append(
            JobPosting(
                source="workday",
                board=source.board,
                external_id=str(external_id),
                company=plain_text(organization.get("name")) or source.company,
                title=plain_text(info.get("title") or summary.get("title")),
                location=plain_text(info.get("location") or location),
                description=plain_text(info.get("jobDescription")),
                url=public_url,
                apply_url=public_url,
                source_published_at=parse_datetime(info.get("startDate") or summary.get("startDate")),
                raw_published_at=str(info.get("startDate") or summary.get("startDate") or info.get("postedOn") or "") or None,
                requisition_id=str(info.get("jobReqId") or external_id),
                employment_type=str(info.get("timeType") or "") or None,
                published_at_confidence="high" if (info.get("startDate") or summary.get("startDate")) else "low",
                metadata={
                    "postedOn": info.get("postedOn") or summary.get("postedOn"),
                    "timeType": info.get("timeType"),
                    "workday_id": info.get("id"),
                },
            )
        )
    if detail_failures:
        warnings.append(f"{detail_failures} Workday detail page(s) failed; run is partial")
    return SourceFetchResult(
        jobs=jobs,
        complete=detail_failures == 0,
        warnings=warnings,
        stats={"summaries": len(summaries_by_path), "detail_failures": detail_failures},
    )


def _item_list_urls(html: str, page_url: str) -> list[str]:
    urls: list[str] = []
    for item_list in _json_ld_objects(html, "ItemList"):
        for element in item_list.get("itemListElement", []):
            if not isinstance(element, dict):
                continue
            value = element.get("item", element)
            if isinstance(value, dict):
                value = value.get("url") or value.get("@id")
            if isinstance(value, str):
                urls.append(urljoin(page_url, value))
    return list(dict.fromkeys(urls))


def _itviec(source: SourceConfig, timeout: int, user_agent: str) -> SourceFetchResult:
    search_urls = source.settings.get("search_urls") or [source.board]
    max_pages = max(1, int(source.settings.get("max_pages", 1)))
    max_jobs = max(1, int(source.settings.get("max_jobs", 100)))
    per_search_quota = max(1, int(source.settings.get("max_jobs_per_search", max_jobs)))
    detail_urls: list[str] = []
    warnings: list[str] = []
    for search_url in search_urls:
        search_detail_urls: list[str] = []
        for page in range(1, max_pages + 1):
            separator = "&" if "?" in search_url else "?"
            page_url = str(search_url) if page == 1 else f"{search_url}{separator}{urlencode({'page': page})}"
            try:
                html = _get_text(page_url, timeout, user_agent)
            except SourceError:
                warnings.append(f"Search page failed: {page_url}")
                break
            urls = _item_list_urls(html, page_url)
            search_detail_urls.extend(urls)
            if not urls or len(set(search_detail_urls)) >= per_search_quota:
                break
        detail_urls.extend(list(dict.fromkeys(search_detail_urls))[:per_search_quota])
    jobs: list[JobPosting] = []
    for detail_url in list(dict.fromkeys(detail_urls))[:max_jobs]:
        try:
            schemas = _json_ld_objects(_get_text(detail_url, timeout, user_agent), "JobPosting")
        except SourceError:
            warnings.append(f"Detail page failed: {detail_url}")
            continue
        if schemas:
            jobs.append(_posting_from_schema(schemas[0], source, detail_url))
    return SourceFetchResult(
        jobs=jobs,
        complete=not warnings,
        warnings=warnings,
        stats={"searches": len(search_urls), "detail_urls": len(set(detail_urls))},
    )


def _sitemap_urls(xml: str) -> list[str]:
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise SourceError(f"Invalid sitemap XML: {exc}") from exc
    return [element.text.strip() for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "loc" and element.text]


def _topdev(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    sitemap_index = str(source.settings.get("sitemap_index") or source.board)
    max_sitemap_pages = max(1, int(source.settings.get("max_sitemap_pages", 5)))
    max_jobs = max(1, int(source.settings.get("max_jobs", 100)))
    keywords = [str(value).casefold() for value in source.settings.get("url_keywords", [])]
    page_maps = _sitemap_urls(_get_text(sitemap_index, timeout, user_agent))[:max_sitemap_pages]
    detail_urls: list[str] = []
    for page_map in page_maps:
        for url in _sitemap_urls(_get_text(page_map, timeout, user_agent)):
            if keywords and not any(_topdev_keyword_match(url, keyword) for keyword in keywords):
                continue
            detail_urls.append(url)
            if len(detail_urls) >= max_jobs:
                break
        if len(detail_urls) >= max_jobs:
            break
    jobs: list[JobPosting] = []
    for detail_url in list(dict.fromkeys(detail_urls)):
        try:
            schemas = _json_ld_objects(_get_text(detail_url, timeout, user_agent), "JobPosting")
        except SourceError:
            continue
        if schemas:
            jobs.append(_posting_from_schema(schemas[0], source, detail_url))
    return jobs


def _topdev_keyword_match(url: str, keyword: str) -> bool:
    slug = match_text(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).replace(" ", "-")
    token = match_text(keyword).replace(" ", "-").strip("-")
    if token == "ai":
        return bool(re.search(r"(?:^|-)ai(?:-|$)", slug))
    return bool(token) and bool(re.search(rf"(?:^|-){re.escape(token)}(?:-|$)", slug))


def _linkedin_import(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    del timeout, user_agent
    path = Path(str(source.settings.get("path") or source.board))
    if not path.exists():
        raise SourceError(f"LinkedIn import file does not exist: {path}")
    jobs: list[JobPosting] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for index, row in enumerate(csv.DictReader(handle), start=1):
            official_url = (row.get("external_url") or "").strip()
            linkedin_url = (row.get("linkedin_url") or row.get("url") or "").strip()
            job_url = official_url or linkedin_url
            if not job_url or not (row.get("title") or "").strip():
                continue
            external_id = (row.get("external_id") or "").strip()
            if not external_id:
                match = re.search(r"/jobs/view/(\d+)", linkedin_url)
                external_id = match.group(1) if match else f"row-{index}"
            jobs.append(
                JobPosting(
                    source="linkedin_import",
                    board=source.board,
                    external_id=external_id,
                    company=(row.get("company") or source.company).strip(),
                    title=(row.get("title") or "").strip(),
                    location=(row.get("location") or "").strip(),
                    description=(row.get("description") or "").strip(),
                    url=job_url,
                    apply_url=official_url or None,
                    source_published_at=parse_datetime(row.get("posted_at")),
                    metadata={"linkedin_url": linkedin_url, "import_row": index},
                )
            )
    return jobs


def _manual_import(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    del timeout, user_agent
    path = Path(str(source.settings.get("path") or source.board))
    if not path.exists():
        raise SourceError(f"Import file does not exist: {path}")
    if path.suffix.casefold() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    elif path.suffix.casefold() in {".json", ".jsonl"}:
        text = path.read_text(encoding="utf-8-sig")
        payload = (
            [json.loads(line) for line in text.splitlines() if line.strip()]
            if path.suffix.casefold() == ".jsonl" else json.loads(text)
        )
        rows = payload if isinstance(payload, list) else payload.get("jobs", [payload])
    else:
        raise SourceError("Manual import supports CSV, JSON, and JSONL")
    jobs: list[JobPosting] = []
    for index, raw in enumerate(rows, start=1):
        row = {str(key): value for key, value in dict(raw).items()}
        url = str(row.get("external_url") or row.get("url") or row.get("source_url") or "").strip()
        title = str(row.get("title") or "").strip()
        if not title or not url:
            continue
        external_id = str(row.get("external_id") or "").strip()
        if not external_id:
            external_id = sha256(f"{url}\n{title}".encode()).hexdigest()[:16]
        original_source = str(row.get("source") or source.settings.get("original_source") or "manual")
        jobs.append(
            JobPosting(
                source=f"{original_source.casefold()}_import",
                board=source.board,
                external_id=external_id,
                company=str(row.get("company") or source.company or "").strip(),
                title=title,
                location=str(row.get("location") or "").strip(),
                description=str(row.get("description") or row.get("text") or "").strip(),
                url=url,
                apply_url=str(row.get("apply_url") or row.get("external_url") or "").strip() or None,
                source_published_at=parse_datetime(row.get("posted_at") or row.get("date_posted")),
                raw_published_at=str(row.get("posted_at") or row.get("date_posted") or "") or None,
                deadline_at=parse_datetime(row.get("deadline")),
                apply_channel="message" if original_source.casefold() in {"facebook", "linkedin"} else "web",
                published_at_confidence="medium" if (row.get("posted_at") or row.get("date_posted")) else "unknown",
                metadata={"original_source": original_source, "import_row": index},
            )
        )
    return jobs


def _feed(source: SourceConfig, timeout: int, user_agent: str) -> SourceFetchResult:
    feed_url = str(source.settings.get("url") or source.board)
    xml = _get_text(feed_url, timeout, user_agent)
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise SourceError(f"Invalid feed XML: {exc}") from exc

    def child_text(element, *names: str) -> str:
        expected = {name.casefold() for name in names}
        for child in element:
            if child.tag.rsplit("}", 1)[-1].casefold() in expected:
                if child.text and child.text.strip():
                    return child.text.strip()
                if child.attrib.get("href"):
                    return child.attrib["href"]
        return ""

    entries = [
        element for element in root.iter()
        if element.tag.rsplit("}", 1)[-1].casefold() in {"item", "entry"}
    ]
    jobs: list[JobPosting] = []
    for index, entry in enumerate(entries):
        title = plain_text(child_text(entry, "title"))
        url = child_text(entry, "link")
        if not title or not url:
            continue
        description = plain_text(child_text(entry, "description", "summary", "content"))
        published = child_text(entry, "pubDate", "published", "updated")
        identifier = child_text(entry, "guid", "id") or sha256(url.encode()).hexdigest()[:16]
        jobs.append(
            JobPosting(
                source="university" if source.settings.get("channel") == "university" else "career_page",
                board=source.board,
                external_id=identifier,
                company=source.company,
                title=title,
                location=plain_text(child_text(entry, "location")),
                description=description,
                url=url,
                apply_url=url,
                source_published_at=parse_datetime(published),
                raw_published_at=published or None,
                published_at_confidence="high" if published else "unknown",
                metadata={"feed_url": feed_url, "entry_index": index},
            )
        )
    return SourceFetchResult(jobs=jobs, stats={"entries": len(entries)})


def _public_pages(source: SourceConfig, timeout: int, user_agent: str) -> SourceFetchResult:
    urls = source.settings.get("urls") or [source.board]
    jobs: list[JobPosting] = []
    warnings: list[str] = []
    for url in urls:
        try:
            schemas = _json_ld_objects(_get_text(str(url), timeout, user_agent), "JobPosting")
        except SourceError as exc:
            warnings.append(str(exc))
            continue
        if not schemas:
            warnings.append(f"No JobPosting JSON-LD found: {url}")
            continue
        jobs.extend(_posting_from_schema(item, source, str(url)) for item in schemas)
    return SourceFetchResult(
        jobs=jobs, complete=not warnings, warnings=warnings,
        stats={"pages": len(urls), "postings": len(jobs)},
    )


FETCHERS = {
    "greenhouse": _greenhouse,
    "lever": _lever,
    "ashby": _ashby,
    "workday": _workday,
    "itviec": _itviec,
    "topdev": _topdev,
    "linkedin_import": _linkedin_import,
    "manual_import": _manual_import,
    "restricted_import": _manual_import,
    "feed": _feed,
    "public_pages": _public_pages,
}


class ConfiguredSourceAdapter:
    def __init__(self, source: SourceConfig):
        self.source = source

    def fetch(self, context: FetchContext) -> SourceFetchResult:
        try:
            fetcher = FETCHERS[self.source.kind.lower()]
        except KeyError as exc:
            raise SourceError(f"Unsupported source kind: {self.source.kind}") from exc
        result = fetcher(self.source, context.timeout_seconds, context.user_agent)
        if isinstance(result, SourceFetchResult):
            fetched = result
        else:
            fetched = SourceFetchResult(jobs=result)
        fetched.jobs = [hydrate_posting(job) for job in fetched.jobs]
        for job in fetched.jobs:
            job.metadata.setdefault("canonical_priority", self.source.policy.canonical_priority)
            job.metadata.setdefault("automation_mode", self.source.policy.automation_mode)
        if self.source.settings.get("vietnam_only"):
            before = len(fetched.jobs)
            fetched.jobs = [job for job in fetched.jobs if _recruits_in_target_vietnam(job)]
            fetched.stats["filtered_outside_vietnam"] = before - len(fetched.jobs)
        fetched.stats.setdefault("fetched", len(fetched.jobs))
        return fetched


def fetch_source(source: SourceConfig, timeout: int, user_agent: str) -> SourceFetchResult:
    return ConfiguredSourceAdapter(source).fetch(FetchContext(timeout, user_agent))


def fetch_jobs(source: SourceConfig, timeout: int, user_agent: str) -> list[JobPosting]:
    """Compatibility wrapper for the original list-returning source API."""
    try:
        return fetch_source(source, timeout, user_agent).jobs
    except KeyError as exc:
        raise SourceError(f"Unsupported source kind: {source.kind}") from exc


def _recruits_in_target_vietnam(job: JobPosting) -> bool:
    if job.city_id in {"ho_chi_minh", "da_nang"}:
        return True
    location = match_text(job.location)
    return job.work_mode == "remote" and bool(re.search(r"\bviet ?nam\b", location))
