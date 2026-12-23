# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========

from camel.loaders import UnstructuredIO
from camel.toolkits.base import BaseToolkit
from camel.toolkits.function_tool import FunctionTool
from camel.toolkits import ImageAnalysisToolkit, ExcelToolkit
from camel.utils import retry_on_error
from camel.logger import get_logger
from camel.models import BaseModelBackend
from chunkr_ai import Chunkr
import requests
import mimetypes
import json
from typing import List, Optional, Tuple, Literal
from urllib.parse import urljoin, urlparse
import ipaddress
import os
import re
import socket
import subprocess
import xmltodict
import nest_asyncio
import traceback
import asyncio
from crawl4ai import AsyncWebCrawler, BrowserConfig

nest_asyncio.apply()

logger = get_logger(__name__)

MAX_REDIRECTS = 10
# IPv6 ranges that carry an IPv4 address in the last 32 bits: IPv4-compatible, IPv4-mapped and NAT64
IPV4_IN_IPV6 = [
    ipaddress.ip_network(network)
    for network in ("::/96", "::ffff:0:0/96", "64:ff9b::/96")
]


def _public_addresses(url: str) -> List[str]:
    r"""Resolve the host of an http(s) URL. Raises `InvalidURL` unless all its addresses are public."""
    parsed_url = urlparse(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        raise requests.exceptions.InvalidURL(f"Not an http(s) URL: {url}")

    try:
        infos = socket.getaddrinfo(parsed_url.hostname, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise requests.exceptions.InvalidURL(f"Cannot resolve the host of {url}: {e}")

    addresses = [info[4][0].split("%")[0] for info in infos]
    for address in map(ipaddress.ip_address, addresses):
        if any(address in network for network in IPV4_IN_IPV6):
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if (
            not address.is_global
            or address.is_multicast
            or getattr(address, "is_site_local", False)
        ):
            raise requests.exceptions.InvalidURL(
                f"URL {url} points to the non-public address {address}"
            )
    return addresses


def _check_public_url(url: str) -> str:
    r"""Return the normalized URL, or raise `InvalidURL` if it does not point to a public address."""
    # Normalize first, so that the host checked here is the host requests connects to
    url = requests.Request("GET", url).prepare().url
    _public_addresses(url)
    return url


class _PublicOnlyProxy:
    r"""A local HTTP proxy for the browser that only connects to public addresses.

    Hooks in the browser miss some connections, such as redirects, prefetches and workers.
    """

    async def __aenter__(self) -> "_PublicOnlyProxy":
        self._tasks = set()
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, limit=2**20
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *args) -> None:
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @property
    def browser_args(self) -> List[str]:
        return [
            f"--proxy-server=http://127.0.0.1:{self.port}",
            "--proxy-bypass-list=<-loopback>",  # use the proxy for localhost too
        ]

    async def _handle(self, reader, writer) -> None:
        upstream = None
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            request_line, *headers = head[:-4].decode("latin-1").split("\r\n")
            method, target, version = request_line.split(" ")
            is_tunnel = method == "CONNECT"
            url = urlparse(f"https://{target}" if is_tunnel else target)
            try:
                addresses = await asyncio.to_thread(_public_addresses, url.geturl())
            except requests.exceptions.RequestException as e:
                logger.warning(f"Blocked a request of the webpage: {e}")
                writer.write(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/html\r\n"
                    b"Connection: close\r\n\r\nBlocked: not a public address."
                )
                await writer.drain()
                return

            port = url.port or (443 if url.scheme == "https" else 80)
            upstream_reader, upstream = await self._connect(addresses, port)
            if is_tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                # One request per connection, because the next one may be for another host
                path = re.sub(r"^[^:/]+://[^/?#]*", "", target)
                path = path if path.startswith("/") else f"/{path}"
                headers = [
                    header
                    for header in headers
                    if not header.lower().startswith(("connection:", "proxy-"))
                ]
                lines = [f"{method} {path} {version}", *headers, "Connection: close"]
                upstream.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))

            copies = [
                asyncio.ensure_future(self._copy(reader, upstream)),
                asyncio.ensure_future(self._copy(upstream_reader, writer)),
            ]
            _, pending = await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
            for copy in pending:
                copy.cancel()
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as e:
            logger.debug(f"Proxy connection failed: {e}")
        finally:
            self._tasks.discard(task)
            writer.close()
            if upstream is not None:
                upstream.close()

    @staticmethod
    async def _connect(addresses: List[str], port: int):
        r"""Connect to one of the checked addresses, so that the name is not resolved again."""
        for address in addresses:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(address, port), timeout=10
                )
            except (OSError, asyncio.TimeoutError) as e:
                logger.debug(f"Cannot connect to {address}: {e}")
        raise OSError(f"Cannot connect to any of {addresses}")

    @staticmethod
    async def _copy(reader, writer) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass  # the other side closed the connection


class DocumentProcessingToolkit(BaseToolkit):
    r"""A class representing a toolkit for processing document and return the content of the document.

    This class provides method for processing docx, pdf, pptx, etc. It cannot process excel files.
    """

    def __init__(
        self, cache_dir: Optional[str] = None, model: Optional[BaseModelBackend] = None
    ):
        self.image_tool = ImageAnalysisToolkit(model=model)
        # self.audio_tool = AudioAnalysisToolkit()
        self.excel_tool = ExcelToolkit()

        self.cache_dir = "tmp/"
        if cache_dir:
            self.cache_dir = cache_dir

        self.uio = UnstructuredIO()

    @retry_on_error()
    def extract_document_content(self, document_path: str) -> Tuple[bool, str]:
        r"""Extract the content of a given document (or url) and return the processed text.
        It may filter out some information, resulting in inaccurate content.

        Args:
            document_path (str): The path of the document to be processed, either a local path or a URL. It can process image, audio files, zip files and webpages, etc.

        Returns:
            Tuple[bool, str]: A tuple containing a boolean indicating whether the document was processed successfully, and the content of the document (if success).
        """

        logger.debug(
            f"Calling extract_document_content function with document_path=`{document_path}`"
        )

        is_url = self._is_url(document_path)
        if is_url:
            # The URL is chosen by the model, so it must not reach internal services
            try:
                _check_public_url(document_path)
            except requests.exceptions.RequestException as e:
                logger.warning(f"Refusing to fetch the URL: {e}")
                return False, f"Refusing to fetch the URL: {e}"

        if any(document_path.endswith(ext) for ext in [".jpg", ".jpeg", ".png"]):
            if is_url:
                downloaded = self._download_file(document_path)
                if downloaded is None:
                    return False, f"Failed to download the image: {document_path}."
                document_path = downloaded[0]
            res = self.image_tool.ask_question_about_image(
                document_path, "Please make a detailed caption about the image."
            )
            return True, res

        # if any(document_path.endswith(ext) for ext in ['.mp3', '.wav']):
        #     res = self.audio_tool.ask_question_about_audio(document_path, "Please transcribe the audio content to text.")
        #     return True, res

        if any(document_path.endswith(ext) for ext in ["xls", "xlsx"]):
            res = self.excel_tool.extract_excel_content(document_path)
            return True, res

        if any(document_path.endswith(ext) for ext in ["zip"]):
            extracted_files = self._unzip_file(document_path)
            return True, f"The extracted files are: {extracted_files}"

        if any(document_path.endswith(ext) for ext in ["json", "jsonl", "jsonld"]):
            with open(document_path, "r", encoding="utf-8") as f:
                content = json.load(f)
            f.close()
            return True, content

        if any(document_path.endswith(ext) for ext in ["py"]):
            with open(document_path, "r", encoding="utf-8") as f:
                content = f.read()
            f.close()
            return True, content

        if any(document_path.endswith(ext) for ext in ["xml"]):
            data = None
            with open(document_path, "r", encoding="utf-8") as f:
                content = f.read()
            f.close()

            try:
                data = xmltodict.parse(content)
                logger.debug(f"The extracted xml data is: {data}")
                return True, data

            except Exception:
                logger.debug(f"The raw xml data is: {content}")
                return True, content

        if self._is_webpage(document_path):
            try:
                extracted_text = self._extract_webpage_content(document_path)
                return True, extracted_text
            except Exception:
                try:
                    elements = self._parse_file_or_url(document_path)
                    if elements is None:
                        logger.error(f"Failed to parse the document: {document_path}.")
                        return False, f"Failed to parse the document: {document_path}."
                    else:
                        # Convert elements list to string
                        elements_str = "\n".join(str(element) for element in elements)
                        return True, elements_str
                except Exception:
                    return False, "Failed to extract content from the webpage."

        else:
            try:
                elements = self._parse_file_or_url(document_path)
                if elements is None:
                    logger.error(f"Failed to parse the document: {document_path}.")
                    return False, f"Failed to parse the document: {document_path}."
                else:
                    # Convert elements list to string
                    elements_str = "\n".join(str(element) for element in elements)
                    return True, elements_str

            except Exception as e:
                logger.error(traceback.format_exc())
                return False, f"Error occurred while processing document: {e}"

    def _is_url(self, path: str) -> bool:
        r"""Judge whether the given path is a URL rather than a local path."""
        try:
            parsed_url = urlparse(path)
        except ValueError:
            return True  # malformed URL, refused by _check_public_url
        return all([parsed_url.scheme, parsed_url.netloc])

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        r"""Send a request, checking the URL and every redirect target before connecting to it."""
        session = requests.Session()  # keeps cookies set by a redirect
        for _ in range(MAX_REDIRECTS + 1):
            url = _check_public_url(url)
            response = session.request(
                method, url, allow_redirects=False, timeout=10, **kwargs
            )
            if not response.is_redirect:
                return response
            response.close()
            url = urljoin(url, response.headers["Location"])
        raise requests.exceptions.TooManyRedirects(
            f"Exceeded {MAX_REDIRECTS} redirects."
        )

    def _parse_file_or_url(self, document_path: str):
        r"""Parse a document with unstructured. URLs are downloaded here, because unstructured follows redirects unchecked."""
        if not self._is_url(document_path):
            return self.uio.parse_file_or_url(document_path)
        downloaded = self._download_file(document_path)
        if downloaded is None:
            return None
        file_path, content_type = downloaded
        return self.uio.parse_file_or_url(file_path, content_type=content_type)

    def _is_webpage(self, url: str) -> bool:
        r"""Judge whether the given URL is a webpage."""
        try:
            if not self._is_url(url):
                return False

            path = urlparse(url).path
            file_type, _ = mimetypes.guess_type(path)
            if file_type is not None and "text/html" in file_type:
                return True

            response = self._request("HEAD", url)
            content_type = response.headers.get("Content-Type", "").lower()

            if "text/html" in content_type:
                return True
            else:
                return False

        except requests.exceptions.RequestException as e:
            # raise RuntimeError(f"Error while checking the URL: {e}")
            logger.warning(f"Error while checking the URL: {e}")
            return False

        except TypeError:
            return True

    @retry_on_error()
    async def _extract_content_with_chunkr(
        self,
        document_path: str,
        output_format: Literal["json", "markdown"] = "markdown",
    ) -> str:
        chunkr = Chunkr(api_key=os.getenv("CHUNKR_API_KEY"))

        result = await chunkr.upload(document_path)

        # result = chunkr.upload(document_path)

        if result.status == "Failed":
            logger.error(
                f"Error while processing document {document_path}: {result.message} using Chunkr."
            )
            return f"Error while processing document: {result.message}"

        # extract document name
        document_name = os.path.basename(document_path)
        output_file_path: str

        if output_format == "json":
            output_file_path = f"{document_name}.json"
            result.json(output_file_path)

        elif output_format == "markdown":
            output_file_path = f"{document_name}.md"
            result.markdown(output_file_path)

        else:
            return "Invalid output format."

        with open(output_file_path, "r") as f:
            extracted_text = f.read()
        f.close()
        return extracted_text

    @retry_on_error()
    def _extract_webpage_content(self, url: str) -> str:
        api_key = os.getenv("FIRECRAWL_API_KEY")
        if api_key is not None:
            from firecrawl import FirecrawlApp

            # Initialize the FirecrawlApp with your API key
            app = FirecrawlApp(api_key=api_key)

            data = app.crawl_url(
                url, params={"limit": 1, "scrapeOptions": {"formats": ["markdown"]}}
            )
            logger.debug(f"Extractred data from {url}: {data}")
            if len(data["data"]) == 0:
                if data["success"]:
                    return "No content found on the webpage."
                else:
                    return "Error while crawling the webpage."

            return str(data["data"][0]["markdown"])
        else:
            logger.warning(
                "Firecrawl API key is not set. Use crawl4ai to extract the content of the webpage."
            )
            return self._extract_webpage_content_with_crawl4ai(url)

    def _extract_webpage_content_with_crawl4ai(self, url: str) -> str:
        r"""Extract the content of a webpage using crawl4ai."""
        try:
            # Use asyncio.run to execute the async function
            return asyncio.run(self._async_extract_webpage_content_with_crawl4ai(url))
        except Exception as e:
            logger.error(f"Error while extracting the content of the webpage: {e}")
            return "Error while extracting the content of the webpage."

    async def _async_extract_webpage_content_with_crawl4ai(self, url: str) -> str:
        r"""Async helper method to extract webpage content using crawl4ai."""

        try:
            async with (
                _PublicOnlyProxy() as proxy,
                AsyncWebCrawler(
                    config=BrowserConfig(verbose=False, extra_args=proxy.browser_args)
                ) as crawler,
            ):
                result = await crawler.arun(url=url)
                if result.markdown:
                    return result.markdown
                else:
                    logger.warning("No markdown content extracted from the webpage.")
                    return "No content found on the webpage."
        except Exception as e:
            logger.error(
                f"Error while extracting the content of the webpage with crawl4ai: {e}"
            )
            return "Error while extracting the content of the webpage."

    def _download_file(self, url: str) -> Optional[Tuple[str, Optional[str]]]:
        r"""Download a file from a URL and save it to the cache directory. Returns the file path and content type."""
        try:
            response = self._request("GET", url, stream=True)
            response.raise_for_status()
            file_name = os.path.basename(urlparse(url).path) or "download"

            os.makedirs(self.cache_dir, exist_ok=True)
            file_path = os.path.join(self.cache_dir, file_name)

            with open(file_path, "wb") as file:
                for chunk in response.iter_content(chunk_size=8192):
                    file.write(chunk)

            content_type = response.headers.get("Content-Type", "").split(";")[0]
            return file_path, content_type or None

        except requests.exceptions.RequestException as e:
            logger.warning(f"Error downloading the file: {e}")
            return None

    def _get_formatted_time(self) -> str:
        import time

        return time.strftime("%m%d%H%M")

    def _unzip_file(self, zip_path: str) -> List[str]:
        if not zip_path.endswith(".zip"):
            raise ValueError("Only .zip files are supported")

        zip_name = os.path.splitext(os.path.basename(zip_path))[0]
        extract_path = os.path.join(self.cache_dir, zip_name)
        os.makedirs(extract_path, exist_ok=True)

        try:
            subprocess.run(["unzip", "-o", zip_path, "-d", extract_path], check=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to unzip file: {e}")

        extracted_files = []
        for root, _, files in os.walk(extract_path):
            for file in files:
                extracted_files.append(os.path.join(root, file))

        return extracted_files

    def get_tools(self) -> List[FunctionTool]:
        r"""Returns a list of FunctionTool objects representing the functions in the toolkit.

        Returns:
            List[FunctionTool]: A list of FunctionTool objects representing the functions in the toolkit.
        """
        return [
            FunctionTool(self.extract_document_content),
        ]  # Added closing triple quotes here
