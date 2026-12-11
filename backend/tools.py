import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Annotated

from langchain.tools import tool
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

API_URL = "https://api.restcountries.com/countries/v5/names.common/"
USER_AGENT = "Mozilla/5.0 (compatible; CountryAgent/1.0)"


def load_env() -> None:
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _transient(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or 500 <= exc.code < 600
    return isinstance(exc, (urllib.error.URLError, TimeoutError, json.JSONDecodeError))


@retry(
    retry=retry_if_exception(_transient),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
    reraise=True,
)
def _fetch_country(name: str) -> dict:
    url = API_URL + urllib.parse.quote(name)
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {os.environ['RC_API_KEY']}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


@tool
def get_country(
    name: Annotated[
        str,
        "Sent to the API exactly as given.",
    ],
) -> str:
    """Look up one country by its common name.

    Returns JSON. A match has found, name, official_name, capitals, population,
    currencies, languages, region, subregion, and area_km2. A miss is
    {"found": false, "name": "<the name given>"}.
    """
    load_env()
    body = _fetch_country(name)
    objects = (body.get("data") or {}).get("objects") or []
    if not objects:
        return json.dumps({"found": False, "name": name})

    country = objects[0]
    names = country.get("names") or {}
    capitals = [
        capital.get("name")
        for capital in country.get("capitals") or []
        if isinstance(capital, dict) and capital.get("name")
    ]
    currencies = [
        {
            "code": item.get("code"),
            "name": item.get("name"),
            "symbol": item.get("symbol"),
        }
        for item in country.get("currencies") or []
        if isinstance(item, dict)
    ]
    languages = [
        language.get("name")
        for language in country.get("languages") or []
        if isinstance(language, dict) and language.get("name")
    ]
    area = country.get("area") or {}
    record = {
        "found": True,
        "name": names.get("common") or name,
        "official_name": names.get("official"),
        "capitals": capitals,
        "population": country.get("population"),
        "currencies": currencies,
        "languages": languages,
        "region": country.get("region"),
        "subregion": country.get("subregion"),
        "area_km2": area.get("kilometers") if isinstance(area, dict) else None,
    }
    return json.dumps(record)
