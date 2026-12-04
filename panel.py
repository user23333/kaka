import base64
import json
import os
import time
from datetime import datetime, timedelta, timezone
from shutil import which
from urllib.parse import urlsplit, urlunsplit
from DrissionPage import Chromium, ChromiumOptions
from DrissionPage.errors import ContextLostError
from lxml import etree
from pyquery import PyQuery as pq

PANEL_FETCH_JS = """
return fetch(arguments[0], {credentials: 'same-origin'}).then(async response => {
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binary = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return JSON.stringify({status: response.status, body: btoa(binary)});
});
"""

def utc_to_cst(utc):
    now = datetime.now(timezone.utc)
    candidates = []
    for year in (now.year - 1, now.year, now.year + 1):
        try:
            candidates.append(datetime.strptime(f"{year}-{utc}", "%Y-%d-%m, %H:%M").replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    if not candidates:
        raise ValueError("Invalid forum date")
    utc_time = min(candidates, key=lambda value: abs(value - now))
    cst_time = utc_time.astimezone(timezone(timedelta(hours=8)))
    return cst_time.strftime("%Y-%m-%d %H:%M:%S")


def markdown_escape(text):
    if not text:
        return ""
    # https://github.com/mattcone/markdown-guide/blob/master/_basic-syntax/escaping-characters.md
    chars = ["\\", "`", "*", "_", "{", "}", "[", "]", "<", ">", "(", ")", "#", "+", "-", ".", "!", "|"]
    table = str.maketrans({char: f"&#{ord(char)};" for char in chars})
    return text.translate(table)


def fetch_blocks(v2):
    url = urlsplit(f'{v2}{time.time_ns()}')
    if url.scheme != 'https' or url.hostname != 'www.unknowncheats.me':
        raise ValueError('Unexpected V2 host')

    address = os.getenv('BROWSER_ADDRESS')
    options = ChromiumOptions(read_file=False)
    options.set_timeouts(page_load=30, script=30)
    if address:
        options.set_address(address).existing_only()
    else:
        options.auto_port().headless(False)
        browser_path = which('google-chrome')
        if browser_path:
            options.set_browser_path(browser_path)

    browser = Chromium(options)
    tab = None
    try:
        tab = browser.new_tab()
        home = urlunsplit((url.scheme, url.netloc, '/forum/index.php', '', ''))
        tab.get(home, retry=0, timeout=30)
        deadline = time.monotonic() + 120
        # Challenge pages also return HTTP 200; wait for the actual forum instead.
        while time.monotonic() < deadline:
            try:
                if tab.run_js('return typeof window.infoPanelsOptions === "object"'):
                    break
            except ContextLostError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError(f'Browser did not reach the forum within 120 seconds (title: {tab.title})')

        result = json.loads(tab.run_js(PANEL_FETCH_JS, url.geturl(), timeout=30))
        if result['status'] != 200:
            raise RuntimeError(f'Forum panel request returned HTTP {result["status"]}')
        raw = base64.b64decode(result['body'], validate=True)
    finally:
        if address:
            if tab is not None:
                tab.close()
        else:
            browser.quit()

    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    blocks = [root.xpath(f'string(//block[@blockid="{i}"])') for i in (1, 2, 3)]
    if not all(blocks):
        raise RuntimeError('V2 response did not contain all three blocks')
    return blocks


def fetch():
    v2 = os.getenv('V2')
    v3 = os.getenv('V3')
    missing = [name for name, value in (('V2', v2), ('V3', v3)) if not value]
    if missing:
        raise RuntimeError(f'Missing environment variables: {", ".join(missing)}')
    hottest_html, files_html, latest_html = fetch_blocks(v2)
    scraped_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    doc = pq(hottest_html)
    hottest = []
    for tr in doc("tr").items():
        tag = tr("td").eq(1).find("a")
        title = tag.attr("title")
        link = tag.attr("href")
        reply = tr("td").eq(2).text()

        if title and link:
            title = markdown_escape(title)
            forum = link.split("/")[0]
            link = v3 + link.split("?")[0]
            hottest.append({"title": title, "link": link, "date": scraped_at, "forum": forum, "reply": reply})

    doc = pq(files_html)
    files = []
    for tr in doc("tr").items():
        tag = tr("td").eq(1).find("a")
        title = tag.attr("title")
        link = tag.attr("href")
        downloads = tr("td").eq(2).text()

        if title and link:
            title = markdown_escape(title)
            link = v3 + link.split("&s=")[0]
            files.append({"title": title, "link": link, "date": scraped_at, "downloads": downloads})

    doc = pq(latest_html)
    latest = []
    for tr in doc("tr").items():
        td = tr("td")
        title = td.eq(0).find("a").attr("title")
        link = td.eq(0).find("a").attr("href")
        date = td.eq(2).text()
        forum = td.eq(3).find("a").attr("title")

        if title and link and date:
            title = markdown_escape(title)
            link = v3 + link.split("?")[0]
            date = utc_to_cst(date)
            latest.append({"title": title, "link": link, "date": date, "forum": forum})

    if not all((hottest, files, latest)):
        raise RuntimeError('Forum panel contained no valid rows in one or more blocks')

    return {"hottest": hottest, "files": files, "latest": latest}
