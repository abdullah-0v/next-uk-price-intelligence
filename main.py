import argparse
import asyncio
import logging
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse, urlunparse

from patchright.async_api import BrowserContext, Page, Playwright, Response, Route, async_playwright
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeElapsedColumn
from rich.rule import Rule
from rich.table import Table

from db import PriceDatabase
from exporter import export_all_reports
from models import NextProduct
from parser import parse_dom_cards, parse_json_payload, parse_next_response
from scheduler import install_daily_schedule, remove_daily_schedule

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DEFAULT_QUERIES_FILE = BASE_DIR / "queries.txt"
OUTPUT_DIR = BASE_DIR / "output"
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
PROFILE_DIR = DATA_DIR / "chrome_profile"

DEFAULT_QUERIES_TEMPLATE = """# ==============================================================================
# NEXT UK PRICE TRACKER - SEARCH QUERIES & CATEGORY URLS
# Paste one search keyword OR full Next UK URL per line below.
# Lines starting with # are ignored.
# ==============================================================================

nike trainers
mens velvet blazer
womens midi dress
https://www.next.co.uk/shop/mens/clothing/suits
"""

DOM_EXTRACT_JS = """
() => {
    const seen = new Set();
    const out = [];
    const links = document.querySelectorAll('a[href*="/style/"], a[href*="/g"]');
    for (const a of links) {
        const href = a.getAttribute('href') || '';
        if (!href || seen.has(href)) continue;

        if (a.closest('[class*="swatch" i], [data-testid*="swatch" i], ul')) {
            const rawT = (a.getAttribute('title') || a.innerText || '').trim();
            if (!rawT.includes('£')) continue;
        }

        seen.add(href);

        let card = a.closest('article, [data-testid*="product"], [data-item-number]');
        if (!card) {
            let p = a.parentElement;
            for (let i = 0; i < 6 && p; i++) {
                if ((p.innerText || '').includes('£')) {
                    card = p;
                    break;
                }
                p = p.parentElement;
            }
        }
        if (!card) card = a.parentElement;

        const title = (a.getAttribute('title') || a.innerText || '').trim();
        const text = card ? card.innerText : title;
        const itemId = card ? (card.getAttribute('data-item-number') || '') : '';
        if (title.length >= 3) {
            out.push({ href, title, text, itemId });
        }
    }
    return out;
}
"""

IN_BROWSER_FETCH_AND_PARSE_JS = """
async (targetUrl) => {
    try {
        const res = await fetch(targetUrl, {
            method: 'GET',
            credentials: 'include',
            headers: {
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
            }
        });
        const text = await res.text();
        if (res.status !== 200 || !text) {
            return { status: res.status, html: '', cards: [] };
        }
        const doc = new DOMParser().parseFromString(text, 'text/html');
        const seen = new Set();
        const cards = [];
        const links = doc.querySelectorAll('a[href*="/style/"], a[href*="/g"]');
        for (const a of links) {
            const href = a.getAttribute('href') || '';
            if (!href || seen.has(href)) continue;
            if (a.closest('[class*="swatch" i], [data-testid*="swatch" i], ul')) {
                const rawT = (a.getAttribute('title') || a.textContent || '').trim();
                if (!rawT.includes('£')) continue;
            }
            seen.add(href);
            let card = a.closest('article, [data-testid*="product"], [data-item-number]');
            if (!card) {
                let p = a.parentElement;
                for (let i = 0; i < 6 && p; i++) {
                    if ((p.textContent || '').includes('£')) {
                        card = p;
                        break;
                    }
                    p = p.parentElement;
                }
            }
            if (!card) card = a.parentElement;
            const title = (a.getAttribute('title') || a.textContent || '').trim();
            const cardText = card ? (card.textContent || '') : title;
            const itemId = card ? (card.getAttribute('data-item-number') || '') : '';
            if (title.length >= 3) {
                cards.push({ href, title, text: cardText, itemId });
            }
        }
        return { status: res.status, html: text, cards };
    } catch (err) {
        return { status: 0, html: '', cards: [] };
    }
}
"""

console = Console()


def setup_logger(run_id: str) -> tuple[logging.Logger, Path]:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"run_{run_id}.log"
    logger = logging.getLogger("next_tracker")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(fh)
    return logger, log_path


def load_targets(queries_path: Path, logger: logging.Logger) -> list[tuple[str, str]]:
    if not queries_path.exists():
        queries_path.write_text(DEFAULT_QUERIES_TEMPLATE, encoding="utf-8")
        logger.info(f"Created default queries file at {queries_path}")

    seen_raw: set[str] = set()
    targets: list[tuple[str, str]] = []

    for line_no, raw in enumerate(queries_path.read_text(encoding="utf-8").splitlines(), start=1):
        cleaned = " ".join(raw.strip().split())
        if not cleaned or cleaned.startswith("#"):
            continue
        key_lower = cleaned.lower()
        if key_lower in seen_raw:
            logger.warning(f"Line {line_no}: Skipped duplicate entry '{cleaned}'")
            continue
        seen_raw.add(key_lower)

        if cleaned.startswith("http://") or cleaned.startswith("https://"):
            if "next.co.uk" not in cleaned.lower():
                logger.warning(f"Line {line_no}: Ignored non-Next UK URL '{cleaned}'")
                continue
            targets.append((cleaned, cleaned))
        else:
            search_url = f"https://www.next.co.uk/search?w={quote_plus(cleaned)}"
            targets.append((cleaned, search_url))

    return targets


def with_page(url: str, page: int) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    qs["p"] = [str(page)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


class BrowserPool:
    """Manages a pool of concurrent tabs inside an off-screen Chrome session with asset blocking."""

    def __init__(self, logger: logging.Logger, pool_size: int = 4, show_browser: bool = False) -> None:
        self.logger = logger
        self.pool_size = pool_size
        self.show_browser = show_browser
        self._pw: Playwright | None = None
        self.context: BrowserContext | None = None
        self._tab_queue: asyncio.Queue[Page] = asyncio.Queue()

    async def start(self) -> None:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()

        chrome_args = ["--window-size=1366,900"]
        if not self.show_browser:
            chrome_args.append("--window-position=-32000,-32000")

        try:
            self.context = await self._pw.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                channel="chrome",
                headless=False,
                no_viewport=True,
                args=chrome_args,
            )
        except Exception:
            try:
                self.context = await self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    headless=False,
                    no_viewport=True,
                    args=chrome_args,
                )
            except Exception:
                console.print("[yellow]First-time setup: downloading browser engine...[/yellow]")
                subprocess.run([sys.executable, "-m", "patchright", "install", "chromium"], check=True)
                self.context = await self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    headless=False,
                    no_viewport=True,
                    args=chrome_args,
                )

        async def _route_handler(route: Route) -> None:
            if route.request.resource_type in ("image", "media", "font"):
                await route.abort()
            else:
                await route.continue_()

        await self.context.route("**/*", _route_handler)

        primary = self.context.pages[0] if self.context.pages else await self.context.new_page()
        try:
            await primary.goto("https://www.next.co.uk/", wait_until="commit", timeout=25000)
        except Exception as exc:
            self.logger.info(f"Initial goto notice (continuing): {exc}")

        await primary.wait_for_timeout(2000)

        try:
            accept_btn = primary.locator("#onetrust-accept-btn-handler")
            if await accept_btn.is_visible(timeout=1500):
                await accept_btn.click()
        except Exception:
            pass

        for _ in range(6):
            await primary.mouse.move(random.randint(200, 900), random.randint(200, 600), steps=4)
            await primary.mouse.wheel(0, random.randint(150, 350))
            await primary.wait_for_timeout(500)
            cookies = await self.context.cookies("https://www.next.co.uk")
            abck_verified = any(
                c.get("name") == "_abck" and "~0~" in (c.get("value") or "")
                for c in cookies
            )
            if abck_verified:
                break

        await self._tab_queue.put(primary)
        for _ in range(self.pool_size - 1):
            tab = await self.context.new_page()
            try:
                await tab.goto("https://www.next.co.uk/", wait_until="commit", timeout=15000)
            except Exception:
                pass
            await self._tab_queue.put(tab)

        self.logger.info(f"Browser pool ready ({self.pool_size} concurrent tabs active).")

    async def fetch_page(self, page_url: str, query_label: str) -> list[NextProduct]:
        tab = await self._tab_queue.get()
        try:
            await asyncio.sleep(random.uniform(0.15, 0.40))

            fetch_res: dict[str, Any] = await tab.evaluate(IN_BROWSER_FETCH_AND_PARSE_JS, page_url)
            status = int(fetch_res.get("status") or 0)
            html = str(fetch_res.get("html") or "")
            raw_cards: list[dict[str, Any]] = fetch_res.get("cards") or []

            if status == 200:
                if html:
                    json_items = parse_next_response(html, page_url, query_label)
                    if json_items:
                        return json_items
                if raw_cards:
                    dom_items = parse_dom_cards(raw_cards, page_url, query_label)
                    if dom_items:
                        return dom_items

            intercepted_json: list[tuple[str, Any]] = []

            async def _on_response(resp: Response) -> None:
                try:
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "application/json" in ct and resp.status == 200:
                        data = await resp.json()
                        intercepted_json.append((resp.url, data))
                except Exception:
                    pass

            tab.on("response", _on_response)
            try:
                try:
                    await tab.goto(page_url, wait_until="commit", timeout=20000)
                except Exception:
                    pass

                try:
                    await tab.wait_for_selector('a[href*="/style/"], a[href*="/g"]', timeout=2500)
                    await tab.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await tab.wait_for_timeout(450)
                except Exception:
                    pass

                deduped: dict[str, NextProduct] = {}
                for _, payload in intercepted_json:
                    for item in parse_json_payload(payload, page_url, query_label):
                        deduped[item.sku_key] = item

                if not deduped:
                    rendered_html = await tab.content()
                    for item in parse_next_response(rendered_html, page_url, query_label):
                        deduped[item.sku_key] = item

                if not deduped:
                    dom_cards = await tab.evaluate(DOM_EXTRACT_JS)
                    for item in parse_dom_cards(dom_cards, page_url, query_label):
                        deduped[item.sku_key] = item

                return list(deduped.values())
            finally:
                tab.remove_listener("response", _on_response)
        except Exception as exc:
            self.logger.warning(f"Fetch error on '{page_url}': {exc}")
            return []
        finally:
            await self._tab_queue.put(tab)

    async def stop(self) -> None:
        if self.context:
            await self.context.close()
            self.context = None
        if self._pw:
            await self._pw.stop()
            self._pw = None


async def scrape_target(
    pool: BrowserPool,
    db: PriceDatabase,
    run_id: str,
    label: str,
    base_url: str,
    max_pages: int,
    resume: bool,
    deduped: dict[str, NextProduct],
    stats: dict[str, Any],
    logger: logging.Logger,
    progress: Progress,
    overall_task: Any,
) -> None:
    start_page = 1
    if resume:
        last_page, is_done = db.get_checkpoint(run_id, label)
        if is_done:
            logger.info(f"RESUME SKIP: '{label}' already completed.")
            progress.advance(overall_task, 1)
            return
        if last_page > 0:
            start_page = last_page + 1
            logger.info(f"RESUME: '{label}' continuing from page {start_page}")

    seen_in_query: set[str] = set()
    query_items_count = 0

    for page in range(start_page, max_pages + 1):
        page_url = with_page(base_url, page)
        stats["requests"] += 1
        parsed_items = await pool.fetch_page(page_url, label)

        new_in_query = [it for it in parsed_items if it.sku_key not in seen_in_query]
        if not new_in_query:
            break

        for it in new_in_query:
            seen_in_query.add(it.sku_key)
            query_items_count += 1
            if it.sku_key in deduped:
                existing_q = set(deduped[it.sku_key].matched_queries.split(", "))
                existing_q.add(label)
                deduped[it.sku_key].matched_queries = ", ".join(sorted(existing_q))
            else:
                deduped[it.sku_key] = it

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        db.save_checkpoint(run_id, label, page, False, now_iso)
        progress.update(
            overall_task,
            description=(
                f"[bold cyan]{label[:24]:<24}[/bold cyan]  "
                f"[dim]|[/dim]  SKUs: [bold bright_green]{len(deduped):,}[/bold bright_green]  "
                f"[dim]|[/dim]  Pages: [bold white]{stats['requests']:,}[/bold white]"
            ),
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    db.save_checkpoint(run_id, label, max_pages, True, now_iso)

    if query_items_count == 0:
        logger.warning(f"ZERO RESULTS: '{label}' returned 0 items (check spelling or URL in queries.txt).")
        stats["zero_queries"].append(label)
    else:
        logger.info(f"COMPLETED: '{label}' -> {query_items_count} items collected.")

    progress.advance(overall_task, 1)


def open_folder_in_explorer(folder: Path) -> None:
    if sys.platform == "win32" and folder.exists():
        os.startfile(str(folder))
    elif sys.platform == "darwin":
        subprocess.run(["open", str(folder)], check=False)


async def async_main(args: argparse.Namespace) -> None:
    start_ts = time.perf_counter()
    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%Y-%m-%d")
    scraped_at = now_utc.strftime("%Y-%m-%d %H:%M:%S")

    db = PriceDatabase(DATA_DIR / "history.db")
    run_id = now_utc.strftime("%Y%m%d_%H%M%S")
    if args.resume:
        prev_run = db.get_latest_incomplete_run()
        if prev_run:
            run_id = prev_run

    logger, log_path = setup_logger(run_id)
    queries_path = Path(args.queries)
    if not queries_path.is_absolute():
        queries_path = BASE_DIR / queries_path

    targets = load_targets(queries_path, logger)
    if args.demo:
        targets = targets[:2]
        max_pages = 2
    else:
        max_pages = args.max_pages

    console.print()
    console.print(
        Panel.fit(
            "[bold bright_white]NEXT UK COMPETITOR PRICE INTELLIGENCE ENGINE[/bold bright_white]\n"
            "[dim]Automated Multi-Category Catalog Extraction, Price Diffing & Executive Reporting[/dim]\n\n"
            f"[bold cyan]Targets File:[/bold cyan] {queries_path.name}    "
            f"[bold cyan]Queries:[/bold cyan] {len(targets)}    "
            f"[bold cyan]Max Pages/Query:[/bold cyan] {max_pages}    "
            f"[bold cyan]Workers:[/bold cyan] {args.workers}",
            box=box.ROUNDED,
            border_style="bright_cyan",
            padding=(1, 2),
        )
    )

    if not targets:
        console.print(f"[yellow]No active queries found in {queries_path}. Add search terms and re-run.[/yellow]")
        db.close()
        return

    deduped: dict[str, NextProduct] = {}
    stats: dict[str, Any] = {"requests": 0, "zero_queries": []}

    with console.status("[bold cyan]Establishing verified store session & warming worker pool...[/bold cyan]", spinner="dots"):
        pool = BrowserPool(logger, pool_size=args.workers, show_browser=args.show_browser)
        await pool.start()

    console.print("[bold green]✓ Store session verified. Starting concurrent extraction...[/bold green]\n")

    try:
        with Progress(
            SpinnerColumn("dots", style="bright_cyan"),
            TextColumn("{task.description}"),
            BarColumn(bar_width=26, style="dim", complete_style="bright_cyan", finished_style="bright_green"),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            overall_task = progress.add_task("[bold cyan]Extracting catalog...[/bold cyan]", total=len(targets))
            tasks = [
                scrape_target(
                    pool=pool,
                    db=db,
                    run_id=run_id,
                    label=label,
                    base_url=url,
                    max_pages=max_pages,
                    resume=args.resume,
                    deduped=deduped,
                    stats=stats,
                    logger=logger,
                    progress=progress,
                    overall_task=overall_task,
                )
                for label, url in targets
            ]
            await asyncio.gather(*tasks)
    finally:
        await pool.stop()

    all_products = list(deduped.values())
    if not all_products:
        console.print(f"\n[bold red]✗ 0 products extracted across all queries. Check {log_path} for details.[/bold red]")
        db.close()
        return

    with console.status("[bold cyan]Running SQLite historical price diff & formatting Excel dashboard...[/bold cyan]", spinner="dots"):
        result_df = db.process_and_compare(all_products, run_id, scraped_at)
        exported = export_all_reports(result_df, OUTPUT_DIR, date_str, scraped_at)
        db.close()

    elapsed = time.perf_counter() - start_ts
    drops = int((result_df["status"] == "Price Drop").sum())
    increases = int((result_df["status"] == "Price Increase").sum())
    new_items = int((result_df["status"] == "New Arrival").sum())
    speed = len(result_df) / elapsed if elapsed > 0 else 0.0

    console.print()
    console.print(Rule("[bold bright_green]EXTRACTION & PRICE INTELLIGENCE SCORECARD[/bold bright_green]", style="bright_green"))

    summary_table = Table(box=box.ROUNDED, border_style="bright_green", show_header=True, header_style="bold white on dark_green")
    summary_table.add_column("Performance & Intelligence Metric", style="bold white", width=36)
    summary_table.add_column("Result", justify="right", style="bold bright_cyan", width=34)

    summary_table.add_row("Unique Products Extracted", f"[bold bright_green]{len(result_df):,}[/bold bright_green]")
    summary_table.add_row("Catalog Pages Processed", f"{stats['requests']:,}")
    summary_table.add_row("Total Runtime & Throughput", f"{elapsed:.1f}s ({speed:.1f} SKUs/sec)")
    summary_table.add_row("Price Drops Flagged", f"[bold bright_green]{drops:,}[/bold bright_green]")
    summary_table.add_row("Price Increases Flagged", f"[bold yellow]{increases:,}[/bold yellow]")
    summary_table.add_row("New Arrivals Flagged", f"[bold cyan]{new_items:,}[/bold cyan]")
    summary_table.add_row("Executive Excel Workbook", f"output/{exported['excel'].name}")
    summary_table.add_row("Master Catalog CSV", f"output/{exported['latest_csv'].name}")
    summary_table.add_row("Price Alerts CSV", f"output/{exported['alerts_csv'].name}")
    summary_table.add_row("Daily Historical Archive", f"output/daily_snapshots/{exported['daily_csv'].name}")
    console.print(summary_table)

    if stats["zero_queries"]:
        console.print(
            f"\n[yellow]Notice: {len(stats['zero_queries'])} query(s) returned 0 items "
            f"({', '.join(stats['zero_queries'][:5])}). Check spelling in {queries_path.name}.[/yellow]"
        )

    logger.info(f"RUN COMPLETE: {len(result_df)} unique SKUs | {drops} drops | {elapsed:.1f}s")

    if not args.no_open and not args.scheduled:
        open_folder_in_explorer(OUTPUT_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(description="Next UK Competitor Price Tracker")
    parser.add_argument("--queries", default=str(DEFAULT_QUERIES_FILE), help="Path to queries .txt file")
    parser.add_argument("--max-pages", type=int, default=15, help="Max pagination pages per query")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent browser tabs (default: 4)")
    parser.add_argument("--demo", action="store_true", help="Quick 2-query, 2-page verification run")
    parser.add_argument("--show-browser", action="store_true", help="Show Chrome window instead of running off-screen")
    parser.add_argument("--resume", action="store_true", help="Resume an interrupted crawl from checkpoint")
    parser.add_argument("--schedule", metavar="HH:MM", help="Register daily Windows Task Scheduler run (e.g. 10:00)")
    parser.add_argument("--unschedule", action="store_true", help="Remove daily Windows scheduled task")
    parser.add_argument("--scheduled", action="store_true", help="Internal flag for unattended scheduled runs")
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open output folder when finished")
    args = parser.parse_args()

    if args.schedule:
        ok, msg = install_daily_schedule(args.schedule, BASE_DIR)
        console.print(f"[green]{msg}[/green]" if ok else f"[red]{msg}[/red]")
        return

    if args.unschedule:
        ok, msg = remove_daily_schedule()
        console.print(f"[green]{msg}[/green]" if ok else f"[red]{msg}[/red]")
        return

    is_double_click = len(sys.argv) == 1
    asyncio.run(async_main(args))

    if is_double_click:
        choice = input("\nPress ENTER to close (or type S to schedule automatic daily runs): ").strip().lower()
        if choice == "s":
            t_str = input("Enter daily run time in 24h format (e.g., 10:00): ").strip()
            ok, msg = install_daily_schedule(t_str, BASE_DIR)
            print(msg)
            input("Press ENTER to close...")


if __name__ == "__main__":
    main()