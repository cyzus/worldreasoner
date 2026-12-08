"""Advanced web fetching tool using crawl4ai for robust content extraction."""

import asyncio
import json
import os
from html import escape
from pathlib import Path
from typing import Any, Dict, Optional

from smolagents import Tool

from src.tools.base.output_models import WebFetchOutput
from src.tools.base.schema_helper import pydantic_to_output_schema

FETCH_EXTRACTION_VERSION = "semantic-body-next-article-fallback-v5"


class WebFetchTool(Tool):
    """Fetch and extract clean content from web pages using crawl4ai.

    This tool provides advanced web scraping capabilities:
    - JavaScript rendering support
    - Clean markdown extraction
    - Metadata extraction (title, description, etc.)
    - Better handling of dynamic content than simple HTTP requests

    Uses crawl4ai for robust content extraction with proper handling of:
    - SPAs (Single Page Applications)
    - Dynamic content loading
    - Content cleaning and formatting
    """

    name = "web_fetch"
    description = """Fetch and extract clean content from a web page URL.
    
    This tool uses advanced web scraping to handle modern websites with JavaScript.
    It returns clean markdown content suitable for LLM processing.
    
    IMPORTANT: this tool doesn't automatically store articles to the database.
    """

    inputs = {
        "url": {"type": "string", "description": "URL to fetch content from"},
        "timeout": {
            "type": "integer",
            "description": "Timeout in seconds (default: 15)",
            "nullable": True,
        },
        "timestamp": {
            "type": "string",
            "description": "Optional timestamp (YYYYMMDDhhmmss) to fetch from Internet Archive",
            "nullable": True,
        },
    }
    output_type = "object"
    output_schema = pydantic_to_output_schema(WebFetchOutput)

    def __init__(self):
        """Initialize the web fetch tool."""
        super().__init__()
        self._crawler = None

    async def _fast_fetch_async(self, url: str, timeout: int = 10) -> Dict[str, Any]:
        """Try a fast fetch with AI-friendly headers.

        Args:
            url: URL to fetch
            timeout: Timeout in seconds

        Returns:
            Dictionary with content if successful, else None
        """
        try:
            import httpx

            headers = {
                "Accept": "text/markdown, text/plain, */*",
                "User-Agent": "MyAI-Agent/1.0 (Hybrid Fetch Controller)",
            }
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=True
            ) as client:
                response = await client.get(url, headers=headers)

                # If we got markdown back directly, great!
                content_type = response.headers.get("Content-Type", "").lower()
                if response.status_code == 200 and (
                    "markdown" in content_type or "text/plain" in content_type
                ):
                    return {
                        "url": str(response.url),
                        "title": "",  # Hard to get without parsing
                        "markdown": response.text,
                        "metadata": {"method": "fast_fetch_markdown"},
                        "success": True,
                    }

                if response.status_code == 200 and "html" in content_type:
                    extracted = self._extract_static_html(response.text)
                    if extracted is not None:
                        title, markdown = extracted
                        return {
                            "url": str(response.url),
                            "title": title,
                            "markdown": markdown,
                            "metadata": {"method": "static_html_markdown"},
                            "success": True,
                        }
                return None
        except Exception:
            return None

    @staticmethod
    def _extract_next_article(html: str) -> Optional[tuple[str, str]]:
        """Read an explicit hydrated article object; never execute page scripts."""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        node = soup.find("script", id="__NEXT_DATA__", type="application/json")
        if node is None:
            return None
        try:
            data = json.loads(node.string or node.get_text())
            article = data["props"]["pageProps"]["pageObject"]
            if article.get("type") != "article":
                return None
            blocks = article.get("contentStructured")
            if not isinstance(blocks, list) or not blocks:
                return None
            parts = []
            for block in blocks:
                if not isinstance(block, dict):
                    return None
                body = block.get("html")
                if isinstance(body, str) and body.strip():
                    parts.append(body)
                elif isinstance(block.get("text"), str):
                    parts.append("<p>" + escape(block["text"]) + "</p>")
            title = escape(str(article.get("title") or ""))
            date = escape(str(article.get("date") or ""))
            reconstructed = "<article><header><h1>" + title + "</h1><time>" + date
            reconstructed += "</time></header>" + "\n".join(parts) + "</article>"
            return WebFetchTool._extract_static_html(reconstructed)
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def _extract_static_html(html: str) -> Optional[tuple[str, str]]:
        """Extract readable Markdown from a substantive static HTML page."""
        try:
            from bs4 import BeautifulSoup
            from markdownify import markdownify

            soup = BeautifulSoup(html, "html.parser")
            # Some legacy pages close <br> tags. html.parser can nest real
            # paragraphs inside them, which markdownify would silently discard.
            for line_break in soup.find_all("br"):
                line_break.insert_before("\n")
                line_break.unwrap()
            # Inline image bytes are not article text. Preserve their alt text
            # without allowing a base64 payload to consume the text budget.
            for image in soup.find_all("img"):
                if str(image.get("src", "")).lower().startswith("data:"):
                    image.replace_with(image.get("alt", ""))
            for element in soup.select(
                "script, style, nav, footer, aside, form, svg, noscript"
            ):
                element.decompose()
            for header in soup.find_all("header"):
                if header.find_parent(["article", "main"]) is None:
                    header.decompose()
            container = (
                soup.find("article")
                or soup.find("main")
                or soup.find(attrs={"role": "main"})
                or soup.body
            )
            if container is None:
                return WebFetchTool._extract_next_article(html)
            visible_text = container.get_text(" ", strip=True)
            if len(visible_text) < 500:
                return WebFetchTool._extract_next_article(html)
            title_element = (
                soup.find("meta", attrs={"property": "og:title"})
                or soup.find("h1")
                or soup.find("title")
            )
            if title_element is None:
                title = ""
            elif title_element.name == "meta":
                title = str(title_element.get("content") or "").strip()
            else:
                title = title_element.get_text(" ", strip=True)
            content = markdownify(str(container), heading_style="ATX").strip()
            return (title, content) if len(content) >= 500 else None
        except Exception:
            return None

    async def _archive_fetch_async(
        self, url: str, timestamp: Optional[str] = None
    ) -> Optional[str]:
        """Check Internet Archive for a snapshot.

        Args:
            url: URL to fetch
            timestamp: Target timestamp (YYYYMMDDhhmmss). If None, defaults to latest.

        Returns:
            The raw snapshot URL if found, else None
        """
        try:
            import httpx

            # If no timestamp provided, we omit it to get the 'latest'
            query_ts = ""
            if timestamp:
                # Clean timestamp to YYYYMMDD style for API
                query_ts = (
                    timestamp.replace("-", "")
                    .replace(":", "")
                    .replace("T", "")
                    .split(".")[0]
                )

            api_url = f"http://archive.org/wayback/available?url={url}"
            if query_ts:
                api_url += f"&timestamp={query_ts}"

            async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
                resp = await client.get(api_url)
                if resp.status_code == 200:
                    data = resp.json()
                    closest = data.get("archived_snapshots", {}).get("closest")
                    if closest and closest.get("available"):
                        snapshot_url = closest["url"]
                        snapshot_ts = closest["timestamp"]
                        # The 'id_' suffix gives us raw HTML without the Wayback toolbar
                        return snapshot_url.replace(
                            f"/{snapshot_ts}/", f"/{snapshot_ts}id_/"
                        )
        except Exception:
            pass
        return None

    async def _fetch_async(
        self,
        url: str,
        timeout: int = 15,
        timestamp: Optional[str] = None,
        allow_archive: bool = True,
    ) -> Dict[str, Any]:
        """Async implementation of web fetching with hybrid strategy.

        Args:
            url: URL to fetch
            timeout: Timeout in seconds
            timestamp: Optional timestamp for historical fetch

        Returns:
            Dictionary with fetched content and metadata
        """
        # 1. Option A: Explicit Archive Fetch (Handled first if timestamp is provided)
        effective_url = url
        is_archived = False
        method = "live_fast"

        if timestamp and allow_archive:
            archive_url = await self._archive_fetch_async(url, timestamp)
            if archive_url:
                effective_url = archive_url
                is_archived = True
                method = "archive_explicit"

        # 2. Option B: Live Fast Fetch (AI-friendly headers)
        if not is_archived:
            fast_result = await self._fast_fetch_async(url, timeout=min(timeout, 10))
            if fast_result:
                return fast_result

            # 3. Option C: Smart Archive Fallback (If fast fetch failed/blocked)
            # Try latest snapshot from Wayback Machine as it's cleaner than a browser
            archive_url = (
                await self._archive_fetch_async(url) if allow_archive else None
            )
            if archive_url:
                effective_url = archive_url
                is_archived = True
                method = "archive_fallback_latest"
                # If we've switched to an archived URL, we should definitely try to fetch it.
                # Since Wayback 'id_' URLs are raw HTML, we still need crawl4ai for extraction.

        # 4. Final Option: Robust Fetch with crawl4ai (Live browser)
        try:
            os.environ.setdefault(
                "CRAWL4_AI_BASE_DIRECTORY",
                str(Path.cwd() / ".cache" / "worldreasoner" / "crawl4ai"),
            )
            from crawl4ai import (
                AsyncWebCrawler,
                BrowserConfig,
                CrawlerRunConfig,
                CacheMode,
            )
            from crawl4ai.content_filter_strategy import PruningContentFilter
            from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

            # Configure browser with stealth and random UA for robust fallback
            browser_config = BrowserConfig(
                headless=True,
                verbose=False,
                user_agent_mode="random",
                enable_stealth=True,
            )

            # Use PruningContentFilter to strip noise and get clean fit_markdown
            md_generator = DefaultMarkdownGenerator(
                content_filter=PruningContentFilter(
                    threshold=0.45, threshold_type="fixed"
                )
            )

            # JS to bypass common consent walls (like Yahoo)
            js_bypass = """
            const bypassConsent = () => {
                const agreeButtons = [
                    'button[name="agree"]', // Yahoo
                    '#L2AGLb', // Google
                    '.consent-give', // Common
                    'button:contains("Accept all")',
                    'button:contains("Agree")'
                ];
                for (const selector of agreeButtons) {
                    try {
                        const btn = document.querySelector(selector);
                        if (btn) {
                            console.log("Found consent button: " + selector);
                            btn.click();
                            return true;
                        }
                    } catch (e) {}
                }
                return false;
            };
            bypassConsent();
            """

            # Configure crawler run (bypass cache, set timeout, magic mode)
            # For Archive URLs, we disable 'magic' and complex waiting as they can break on Wayback wrappers
            crawler_config = CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                page_timeout=timeout * 1000,
                markdown_generator=md_generator,
                magic=not is_archived,  # Disable magic for Archive URLs to avoid script interference
                js_code=js_bypass if not is_archived else None,
                wait_for="body:not(.wizard):not(.consent-page)"
                if not is_archived
                else None,
                delay_before_return_html=2.0 if not is_archived else 0.5,
            )

            # Fetch the page using context manager
            async with AsyncWebCrawler(config=browser_config) as crawler:
                result = await crawler.arun(effective_url, config=crawler_config)

            if not result.success:
                return {
                    "url": url,
                    "success": False,
                    "error": result.error_message or "Failed to fetch page",
                }

            # Extract metadata
            metadata = {}
            if result.metadata:
                metadata = {
                    "description": result.metadata.get("description", ""),
                    "keywords": result.metadata.get("keywords", ""),
                    "author": result.metadata.get("author", ""),
                    "method": method if is_archived else "robust_fetch_crawl4ai",
                    "is_archived": is_archived,
                    "original_url": url if is_archived else None,
                }

            # Extract clean markdown: prefer fit_markdown (noise-filtered), fall back to raw_markdown
            md_content = result.markdown
            if hasattr(md_content, "fit_markdown") and md_content.fit_markdown:
                clean_markdown = md_content.fit_markdown
            elif hasattr(md_content, "raw_markdown") and md_content.raw_markdown:
                clean_markdown = md_content.raw_markdown
            else:
                clean_markdown = str(md_content) if md_content else ""

            # The browser fallback can retain whole-site navigation even when
            # a publisher supplies a substantive semantic article container.
            if getattr(result, "html", None):
                from bs4 import BeautifulSoup

                rendered = BeautifulSoup(result.html, "html.parser")
                body = rendered.select_one("article, main, [role='main']")
                if body is not None and len(body.get_text(" ", strip=True)) >= 500:
                    extracted = self._extract_static_html(result.html)
                    if extracted is not None:
                        _, clean_markdown = extracted
                        metadata["text_extraction"] = FETCH_EXTRACTION_VERSION

            # Build response
            response = {
                "url": result.url,
                "title": result.metadata.get("title", "") if result.metadata else "",
                "markdown": clean_markdown,
                "metadata": metadata,
                "success": True,
            }

            return response

        except ImportError:
            return {
                "url": url,
                "success": False,
                "error": "crawl4ai is not installed. Install it with: pip install crawl4ai",
            }
        except Exception as e:
            return {
                "url": url,
                "success": False,
                "error": f"Error fetching URL: {str(e)}",
            }

    def forward(
        self, url: str, timeout: int = 15, timestamp: Optional[str] = None
    ) -> WebFetchOutput:
        """Fetch web page content.

        Args:
            url: URL to fetch
            timeout: Maximum time to wait in seconds
            timestamp: Optional timestamp for historical fetch

        Returns:
            WebFetchOutput Pydantic model with fetched content
        """
        # Check if we're already in an async context
        try:
            loop = asyncio.get_running_loop()
            # We're in an async context - run coroutine in a new thread with its own event loop
            import concurrent.futures

            def run_in_thread():
                """Run the async function in a new thread with a new event loop."""
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                try:
                    return new_loop.run_until_complete(
                        self._fetch_async(url, timeout, timestamp)
                    )
                finally:
                    new_loop.close()

            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(run_in_thread)
                result = future.result()
        except RuntimeError:
            # No event loop running, safe to create one
            result = asyncio.run(self._fetch_async(url, timeout, timestamp))

        # Convert dict result to Pydantic model
        content = result.get("markdown", "") or ""
        if len(content) > 50_000:
            content = content[:50_000] + "\n\n[Content truncated at 50,000 characters]"
        return WebFetchOutput(
            url=result.get("url", url),
            title=result.get("title", ""),
            content=content,
            metadata=result.get("metadata", {}),
            success=result.get("success", False),
            error=result.get("error"),
        )

    async def forward_async(
        self, url: str, timeout: int = 15, timestamp: Optional[str] = None
    ) -> WebFetchOutput:
        """Async version of forward for use in async contexts.

        Args:
            url: URL to fetch
            timeout: Maximum time to wait in seconds
            timestamp: Optional timestamp for historical fetch

        Returns:
            WebFetchOutput Pydantic model with fetched content
        """
        result = await self._fetch_async(url, timeout, timestamp)
        # Convert dict result to Pydantic model
        content = result.get("markdown", "") or ""
        if len(content) > 50_000:
            content = content[:50_000] + "\n\n[Content truncated at 50,000 characters]"
        return WebFetchOutput(
            url=result.get("url", url),
            title=result.get("title", ""),
            content=content,
            metadata=result.get("metadata", {}),
            success=result.get("success", False),
            error=result.get("error"),
        )

    async def fetch_snapshot_async(
        self, url: str, timeout: int = 30, timestamp: Optional[str] = None
    ) -> WebFetchOutput:
        """Fetch a preservation snapshot without the agent-output size cap."""
        result = await self._fetch_async(url, timeout, timestamp)
        if timestamp and not result.get("success", False):
            archive_error = result.get("error")
            result = await self._fetch_async(
                url,
                timeout,
                timestamp=None,
                allow_archive=False,
            )
            metadata = dict(result.get("metadata", {}))
            metadata["archive_attempt_error"] = archive_error
            metadata["fallback_after_archive_failure"] = True
            result["metadata"] = metadata
        return WebFetchOutput(
            url=result.get("url", url),
            title=result.get("title", ""),
            content=result.get("markdown", "") or "",
            metadata=result.get("metadata", {}),
            success=result.get("success", False),
            error=result.get("error"),
        )
