"""Read public company career listings and normalize them for the worker."""

import json
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen


def read(url, payload=None):
    headers = {"User-Agent": "personal-job-alerts/1.0"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    with urlopen(Request(url, data, headers), timeout=20) as response:
        return response.read().decode("utf-8")


def embedded(page, marker, *, last=False):
    _, found, tail = page.rpartition(marker) if last else page.partition(marker)
    if not found:
        raise ValueError("Career page did not contain its expected listing data")
    return json.JSONDecoder().raw_decode(tail.lstrip())[0]


def url_with(base, **params):
    return f"{base}?{urlencode(params)}"


def location_text(place, mode=None):
    if not mode:
        return place
    if mode.casefold() == "remote" and any(part.strip().casefold() == "india" for part in place.split(",")):
        return f"Remote - India ({place})"
    return " - ".join(filter(None, (mode, place)))


def listing(posting_id, title, location, url, content):
    return {
        "id": str(posting_id), "title": title, "location": {"name": location},
        "absolute_url": url, "content": content,
    }


def apple_page(url):
    payload = embedded(read(url), "window.__staticRouterHydrationData = JSON.parse(")
    return json.loads(payload)["loaderData"]


def apple(source, relevant):
    base = source["url"]
    for page in range(1, source["pages"] + 1):
        results = apple_page(url_with(f"{base}/search", page=page))["search"]
        rows = results["searchResults"]
        for row in rows:
            title = row["postingTitle"]
            if row.get("managedPipelineRole") or not relevant(title):
                continue
            posting_id = row["id"]
            url = f"{base}/details/{quote(posting_id, safe='')}/{quote(row['transformedPostingTitle'], safe='-')}"
            detail = apple_page(url)["jobDetails"]["jobsData"]
            places = {
                place.get("countryName") or place.get("name") or ""
                for place in detail["locations"]
            }
            mode = "Remote" if detail.get("homeOffice") is True else None
            location = location_text(", ".join(sorted(filter(None, places))), mode)
            content = "\n".join(detail.get(key) or "" for key in (
                "jobSummary", "description", "minimumQualifications",
            ))
            yield listing(posting_id, title, location, url, content)
        if not rows or page * len(rows) >= results["totalRecords"]:
            break


def oracle(source, relevant):
    base, site = source["url"], source["site"]
    api = f"{base}/hcmRestApi/resources/latest"
    for page in range(source["pages"]):
        offset = page * 100
        query = url_with(f"{api}/recruitingCEJobRequisitions", onlyData="true", expand="requisitionList",
                         finder=f"findReqs;siteNumber={site},limit=100,offset={offset},sortBy=POSTING_DATES_DESC")
        results = json.loads(read(query))["items"][0]
        if results["SiteNumber"] != site:
            raise ValueError("Oracle returned a different career site")
        rows = results["requisitionList"]
        for row in rows:
            title = row["Title"]
            if not relevant(title):
                continue
            posting_id = row["Id"]
            url = f"{source['career_url']}/job/{quote(str(posting_id), safe='')}"
            query = url_with(f"{api}/recruitingCEJobRequisitionDetails", onlyData="true", expand="all",
                             finder=f"ById;Id={posting_id},siteNumber={site}")
            detail = json.loads(read(query))["items"][0]
            if detail["Id"] != posting_id:
                raise ValueError("Oracle returned a different posting")
            location = location_text(detail.get("PrimaryLocation") or "", detail.get("WorkplaceType"))
            content = "\n".join(detail.get(key) or "" for key in (
                "ExternalDescriptionStr", "ExternalQualificationsStr", "ExternalResponsibilitiesStr",
            ))
            yield listing(posting_id, title, location, url, content)
        if not rows or offset + len(rows) >= results["TotalJobsCount"]:
            break


def phenom(source, relevant):
    base = source["url"]
    for page in range(source["pages"]):
        offset = page * 10
        query = url_with(f"{base}/search-results", **{"from": offset, "s": 1})
        results = embedded(read(query), '"eagerLoadRefineSearch":')
        if results["status"] != 200:
            raise ValueError("Phenom search did not succeed")
        rows = results["data"]["jobs"]
        for row in rows:
            title = row["title"]
            if not relevant(title):
                continue
            posting_id = row["jobId"]
            slug = "-".join(title.split())
            url = f"{base}/job/{quote(row['jobSeqNo'], safe='')}/{quote(slug, safe='-')}"
            details = embedded(read(url), '"jobDetail":', last=True)
            if details["status"] != 200:
                raise ValueError("Phenom detail did not succeed")
            job = details["data"]["job"]
            if str(job["jobId"]) != str(posting_id):
                raise ValueError("Phenom returned a different posting")
            location = location_text(row.get("location") or "", row.get("RemoteType"))
            yield listing(posting_id, title, location, url, job.get("description") or "")
        if not rows or offset + len(rows) >= results["totalHits"]:
            break


def workday(source, relevant):
    api = source["url"]
    for page in range(source["pages"]):
        offset = page * 20
        payload = {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": ""}
        results = json.loads(read(f"{api}/jobs", payload))
        rows = results["jobPostings"]
        for row in rows:
            if not relevant(row["title"]):
                continue
            path = row["externalPath"]
            if not path.startswith("/job/"):
                raise ValueError("Unexpected Workday job path")
            job = json.loads(read(f"{api}{path}"))["jobPostingInfo"]
            place = job.get("location") or row.get("locationsText") or ""
            location = location_text(place, job.get("remoteType"))
            yield listing(job["jobReqId"], row["title"], location, job["externalUrl"], job["jobDescription"])
        if not rows or offset + len(rows) >= results["total"]:
            break


PROVIDERS = {"apple": apple, "oracle": oracle, "phenom": phenom, "workday": workday}


def validate_source(source):
    if not isinstance(source, dict) or source.get("provider") not in PROVIDERS:
        return False
    if not isinstance(source.get("company"), str) or not source["company"].strip():
        return False
    if type(source.get("pages")) is not int or not 1 <= source["pages"] <= 20:
        return False
    keys = ("url", "career_url") if source["provider"] == "oracle" else ("url",)
    for key in keys:
        value = source.get(key)
        if not isinstance(value, str):
            return False
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
            return False
    return source["provider"] != "oracle" or (
        isinstance(source.get("site"), str) and bool(source["site"].strip())
    )
