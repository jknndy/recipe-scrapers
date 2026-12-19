import functools
import logging
import re
from collections import OrderedDict
from collections.abc import Iterator
from typing import ClassVar, Optional, Union
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from recipe_scrapers.settings import settings

from ._interface import PluginInterface

logging.basicConfig()
logger = logging.getLogger(__name__)


class BestImagePlugin(PluginInterface):
    """Select the best available recipe image when requested."""

    run_on_hosts = ("*",)
    run_on_methods = ("image",)

    _DIMENSION_PATTERN = re.compile(
        r"(?:^|[^0-9])(?P<width>\d{2,5})[xX](?P<height>\d{2,5})(?:[^0-9]|$)"
    )
    _THUMBOR_WIDTH_PATTERN = re.compile(r"/(\d{2,5})x0?(?:/|$)")
    _AT_QUALITY_PATTERN = re.compile(r"/(\d{2,5})@\d{1,3}(?:\.[A-Za-z0-9]+)?(?:$|[?#])")
    _WIDTH_RENDITION_PATTERN = re.compile(r"/(\d{2,5})w(?:/|$)")
    _PX_THUMB_PATTERN = re.compile(r"/(\d{2,5})px-", re.IGNORECASE)
    _CLOUDINARY_WIDTH_PATTERN = re.compile(r"(?:^|[,/])w_(\d{2,5})(?:[,/]|$)")
    _CLOUDINARY_HEIGHT_PATTERN = re.compile(r"(?:^|[,/])h_(\d{2,5})(?:[,/]|$)")
    _QUERY_WIDTH_PATTERN = re.compile(r"[?&](?:w|width|wid)=(\d{2,5})", re.IGNORECASE)
    _QUERY_HEIGHT_PATTERN = re.compile(r"[?&](?:h|height|hei)=(\d{2,5})", re.IGNORECASE)
    _QUERY_PAIR_PATTERN = re.compile(
        r"[?&](?:fit|resize)=(\d{2,5})(?:%2C|,)(\d{2,5})", re.IGNORECASE
    )
    _RESIZE_WIDTH_PATTERN = re.compile(
        r"[?&]resize=(\d{2,5})(?::\*|(?:%2C|,)\*|&|$)", re.IGNORECASE
    )
    _RULE_WIDTH_PATTERN = re.compile(r"[?&]rule=w(\d{2,5})", re.IGNORECASE)
    _RULE_HEIGHT_PATTERN = re.compile(r"[?&]rule=h(\d{2,5})", re.IGNORECASE)
    _FORMAT_WIDTH_PATTERN = re.compile(r"[?&]format=(\d{2,5})w\b", re.IGNORECASE)
    _FOCAL_PATTERN = re.compile(r"(?:focal|crop)\([^)]*\)", re.IGNORECASE)
    _WP_SIZE_SUFFIX_PATTERN = re.compile(r"-\d{2,5}x\d{2,5}(?=\.[A-Za-z0-9]+$)")
    _SIZE_CLASS_PATTERN = re.compile(
        r"/(?:orig|original|lg|md|sm|xs|xl|large|medium|small)/", re.IGNORECASE
    )
    _HASH_TIMESTAMP_PATTERN = re.compile(r"-[0-9a-f]{6,}-\d{6,}$", re.IGNORECASE)
    _JUNK_FILENAME_PATTERN = re.compile(
        r"(?:favicon|apple-touch-icon|site-icon)"
        r"|^(?:icon|logo)(?:[._-]|$)"
        r"|(?:[._-](?:icon|logo))$",
        re.IGNORECASE,
    )
    _OG_IMAGE_PROPS = frozenset({"og:image", "og:image:url", "og:image:secure_url"})
    _TWITTER_IMAGE_PROPS = frozenset({"twitter:image", "twitter:image:src"})
    _SIZE_QUERY_KEYS = frozenset(
        {
            "w",
            "h",
            "width",
            "height",
            "wid",
            "hei",
            "q",
            "quality",
            "auto",
            "fit",
            "crop",
            "dpr",
            "resize",
            "rule",
            "format",
            "ssl",
            "strip",
            "rect",
        }
    )
    _SOURCE_PRIORITY: ClassVar[dict[str, int]] = {
        "primary": 3,
        "schema": 2,
        "opengraph": 1,
        "twitter": 1,
    }

    @classmethod
    def run(cls, decorated):
        @functools.wraps(decorated)
        def decorated_method_wrapper(self, *args, **kwargs):
            logger.setLevel(settings.LOG_LEVEL)
            class_name = self.__class__.__name__
            method_name = decorated.__name__
            logger.debug(
                f"Decorating: {class_name}.{method_name}() with BestImagePlugin"
            )

            image = decorated(self, *args, **kwargs)

            if not getattr(self, "best_image_selection", False):
                return image

            candidates = cls._collect_candidates(self, image)
            if not candidates:
                return image

            best = cls._select_best_candidate(candidates)
            return best or image

        return decorated_method_wrapper

    @classmethod
    def _collect_candidates(cls, scraper, image) -> list[dict]:
        candidates: "OrderedDict[str, dict]" = OrderedDict()
        base_url = cls._resolve_base_url(getattr(scraper, "url", ""))

        def register(entry, source: str) -> None:
            for normalized in cls._normalize_entries(entry):
                cls._merge_candidate(candidates, normalized, source, base_url)

        register(image, "primary")

        schema_images = getattr(getattr(scraper, "schema", None), "data", {})
        if isinstance(schema_images, dict):
            register(schema_images.get("image"), "schema")

        cls._collect_meta_image_candidates(scraper, candidates, base_url)

        return list(candidates.values())

    @classmethod
    def _normalize_entries(cls, entry) -> Iterator[dict]:
        if not entry:
            return

        if isinstance(entry, (list, tuple, set)):
            for item in entry:
                yield from cls._normalize_entries(item)
            return

        if isinstance(entry, dict):
            yield from cls._normalize_schema_object(entry)
            return

        if isinstance(entry, str):
            entry = entry.strip()
            if not entry:
                return
            yield {"url": entry, "width": None, "height": None}
            return

    @classmethod
    def _normalize_schema_object(cls, entry: dict) -> Iterator[dict]:
        width = cls._parse_dimension(
            entry.get("width") or entry.get("pixelWidth") or entry.get("contentWidth")
        )
        height = cls._parse_dimension(
            entry.get("height")
            or entry.get("pixelHeight")
            or entry.get("contentHeight")
        )
        urls = []
        for key in ("url", "@id", "contentUrl"):
            value = entry.get(key)
            if not value:
                continue
            if isinstance(value, (list, tuple, set)):
                urls.extend(value)
            else:
                urls.append(value)
            if key in {"url", "@id"}:
                break
        if not urls:
            thumbnail = entry.get("thumbnailUrl")
            if thumbnail:
                if isinstance(thumbnail, (list, tuple, set)):
                    urls.extend(thumbnail)
                else:
                    urls.append(thumbnail)

        seen = set()
        usable_urls = []
        for url in urls:
            if url is None:
                continue
            text = str(url).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            usable_urls.append(text)

        shared_size = len(usable_urls) == 1
        for url in usable_urls:
            yield {
                "url": url,
                "width": width if shared_size else None,
                "height": height if shared_size else None,
            }

    @classmethod
    def _collect_meta_image_candidates(
        cls,
        scraper,
        candidates: "OrderedDict[str, dict]",
        base_url: str,
    ) -> None:
        soup = getattr(scraper, "soup", None)
        if soup is None:
            return

        state = {
            "images": {},
            "og_block": [],
            "og_block_has_image": False,
            "og_block_has_size": False,
            "twitter_url": None,
            "pending_og": {"width": None, "height": None},
            "pending_twitter": {"width": None, "height": None},
        }

        for meta in soup.find_all("meta"):
            prop = (meta.get("property") or meta.get("name") or "").lower()
            content = meta.get("content")
            if not content:
                continue
            cls._consume_meta_image_tag(state, candidates, base_url, prop, content)

    @classmethod
    def _consume_meta_image_tag(
        cls, state, candidates, base_url: str, prop: str, content: str
    ) -> None:
        if prop in cls._OG_IMAGE_PROPS:
            cls._register_og_image(state, candidates, base_url, prop, content.strip())
        elif prop in cls._TWITTER_IMAGE_PROPS:
            cls._register_twitter_image(state, candidates, base_url, content.strip())
        elif prop in {"og:image:width", "og:image:height"}:
            cls._apply_meta_size(
                state,
                candidates,
                base_url,
                family="og",
                key="width" if prop.endswith("width") else "height",
                value=content,
            )
        elif prop in {"twitter:image:width", "twitter:image:height"}:
            cls._apply_meta_size(
                state,
                candidates,
                base_url,
                family="twitter",
                key="width" if prop.endswith("width") else "height",
                value=content,
            )

    @staticmethod
    def _ensure_meta_image(state, url: str) -> dict:
        images = state["images"]
        if url not in images:
            images[url] = {"url": url, "width": None, "height": None}
        return images[url]

    @classmethod
    def _register_og_image(cls, state, candidates, base_url, prop, url) -> None:
        if prop == "og:image" and (
            state["og_block_has_image"] or state["og_block_has_size"]
        ):
            state["og_block"] = []
            state["og_block_has_image"] = False
            state["og_block_has_size"] = False
        if url not in state["og_block"]:
            state["og_block"].append(url)
        if prop == "og:image":
            state["og_block_has_image"] = True
        current = cls._ensure_meta_image(state, url)
        pending = state["pending_og"]
        if pending["width"] is not None and current["width"] is None:
            current["width"] = pending["width"]
        if pending["height"] is not None and current["height"] is None:
            current["height"] = pending["height"]
        state["pending_og"] = {"width": None, "height": None}
        cls._merge_candidate(candidates, current, "opengraph", base_url)

    @classmethod
    def _register_twitter_image(cls, state, candidates, base_url, url) -> None:
        state["twitter_url"] = url
        current = cls._ensure_meta_image(state, url)
        pending = state["pending_twitter"]
        if pending["width"] is not None and current["width"] is None:
            current["width"] = pending["width"]
        if pending["height"] is not None and current["height"] is None:
            current["height"] = pending["height"]
        state["pending_twitter"] = {"width": None, "height": None}
        cls._merge_candidate(candidates, current, "twitter", base_url)

    @classmethod
    def _apply_meta_size(
        cls, state, candidates, base_url, family: str, key: str, value
    ) -> None:
        parsed = cls._parse_dimension(value)
        if family == "og":
            if not state["og_block"]:
                state["pending_og"][key] = parsed
                return
            state["og_block_has_size"] = True
            targets = list(state["og_block"])
            source = "opengraph"
        else:
            if state["twitter_url"] is None:
                state["pending_twitter"][key] = parsed
                return
            targets = [state["twitter_url"]]
            source = "twitter"

        for url in targets:
            current = cls._ensure_meta_image(state, url)
            if parsed is not None:
                current[key] = parsed
            cls._merge_candidate(candidates, current, source, base_url)

    @classmethod
    def _merge_candidate(
        cls,
        candidates: "OrderedDict[str, dict]",
        candidate: Union[dict, None],
        source: str,
        base_url: str = "",
    ) -> None:
        if not candidate:
            return

        url = cls._normalize_url(candidate.get("url"), base_url)
        if not url:
            return

        width = cls._parse_dimension(candidate.get("width"))
        height = cls._parse_dimension(candidate.get("height"))
        key = cls._merge_key(url)

        existing = candidates.get(key)
        if existing is None:
            candidates[key] = {
                "url": url,
                "width": width,
                "height": height,
                "sources": {source},
                "order": len(candidates),
            }
            return

        if url.startswith("https://"):
            existing["url"] = url
        cls._merge_dimensions(existing, width, height)
        existing.setdefault("sources", set()).add(source)

    @classmethod
    def _merge_dimensions(cls, existing: dict, width, height) -> None:
        current_width = existing.get("width")
        current_height = existing.get("height")
        if width is None and height is None:
            return

        current_area = cls._area(current_width, current_height)
        new_area = cls._area(width, height)
        if current_area and new_area:
            if new_area > current_area:
                existing["width"] = width
                existing["height"] = height
            return

        if current_width is None and width is not None:
            existing["width"] = width
        if current_height is None and height is not None:
            existing["height"] = height

    @staticmethod
    def _area(width, height) -> Optional[int]:
        if width and height:
            return int(width) * int(height)
        return None

    @staticmethod
    def _resolve_base_url(url: str) -> str:
        url = (url or "").strip()
        if not url:
            return ""
        if url.startswith("//"):
            return "https:" + url
        if not url.startswith(("http://", "https://")):
            url = "https://" + url.lstrip("/")
        return url

    @classmethod
    def _normalize_url(cls, url, base_url: str = "") -> Optional[str]:
        if url is None:
            return None

        url = str(url).strip()
        if not url or url.startswith("data:"):
            return None

        if url.startswith("//"):
            url = "https:" + url
        elif not url.startswith(("http://", "https://")):
            resolved_base = cls._resolve_base_url(base_url)
            if resolved_base:
                url = urljoin(resolved_base, url)

        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return None

        if parts.fragment:
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        return url

    @staticmethod
    def _merge_key(url: str) -> str:
        parts = urlsplit(url)
        return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))

    @classmethod
    def _is_junk_url(cls, url: str) -> bool:
        filename = urlsplit(url).path.rsplit("/", 1)[-1]
        stem = filename.rsplit(".", 1)[0]
        return bool(cls._JUNK_FILENAME_PATTERN.search(stem))

    @classmethod
    def _source_priority(cls, sources: set[str]) -> int:
        if not sources:
            return 0
        return max(cls._SOURCE_PRIORITY.get(source, 0) for source in sources)

    @classmethod
    def _parse_dimension(cls, value):
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            match = re.search(r"\d+", value)
            if match:
                try:
                    return int(match.group())
                except ValueError:
                    return None
            return None
        if isinstance(value, dict):
            for key in ("value", "maxValue", "minValue"):
                if key in value:
                    parsed = cls._parse_dimension(value[key])
                    if parsed is not None:
                        return parsed
        return None

    @classmethod
    def _select_best_candidate(cls, candidates: list[dict]) -> Optional[str]:
        usable = []
        for candidate in candidates:
            prepared = dict(candidate)
            cls._ensure_dimensions(prepared)
            prepared["identity"] = cls._image_identity(prepared.get("url", ""))
            if not cls._is_junk_url(prepared.get("url", "")):
                usable.append(prepared)

        if not usable:
            return None

        groups: "OrderedDict[str, list[dict]]" = OrderedDict()
        for candidate in usable:
            groups.setdefault(candidate["identity"], []).append(candidate)

        representatives = []
        for members in groups.values():
            representative = members[0]
            for member in members[1:]:
                if cls._is_better_same_file(member, representative):
                    representative = member
            ranked = dict(representative)
            if representative.get("width") or representative.get("height"):
                ranked["rank_width"] = representative.get("width")
                ranked["rank_height"] = representative.get("height")
            else:
                ranked["rank_width"], ranked["rank_height"] = cls._group_rank_size(
                    members
                )
            representatives.append(ranked)

        best_candidate = representatives[0]
        for candidate in representatives[1:]:
            if cls._is_better_group(candidate, best_candidate):
                best_candidate = candidate
        return best_candidate.get("url")

    @classmethod
    def _group_rank_size(
        cls, members: list[dict]
    ) -> tuple[Optional[int], Optional[int]]:
        best_area = 0
        best_pair: tuple[Optional[int], Optional[int]] = (None, None)
        best_width = None
        best_height = None
        for member in members:
            width = member.get("width")
            height = member.get("height")
            area = cls._area(width, height) or 0
            if area > best_area:
                best_area = area
                best_pair = (width, height)
            if width and (best_width is None or int(width) > int(best_width)):
                best_width = int(width)
            if height and (best_height is None or int(height) > int(best_height)):
                best_height = int(height)
        if best_area:
            return best_pair
        return best_width, best_height

    @classmethod
    def _is_better_same_file(cls, candidate: dict, current: dict) -> bool:
        candidate_clean = cls._url_looks_well_formed(candidate.get("url", ""))
        current_clean = cls._url_looks_well_formed(current.get("url", ""))
        if candidate_clean != current_clean:
            return candidate_clean

        size_cmp = cls._compare_known_size(candidate, current)
        if size_cmp != 0:
            return size_cmp > 0

        candidate_original = cls._is_unsized_original(candidate)
        current_original = cls._is_unsized_original(current)
        if candidate_original != current_original:
            return candidate_original

        return cls._is_better_tiebreak(candidate, current)

    @classmethod
    def _is_better_group(cls, candidate: dict, current: dict) -> bool:
        size_cmp = cls._compare_rank_size(candidate, current)
        if size_cmp != 0:
            return size_cmp > 0
        return cls._is_better_tiebreak(candidate, current)

    @classmethod
    def _compare_rank_size(cls, candidate: dict, current: dict) -> int:
        left = {
            "width": candidate.get("rank_width"),
            "height": candidate.get("rank_height"),
        }
        right = {
            "width": current.get("rank_width"),
            "height": current.get("rank_height"),
        }
        left_area = cls._area(left["width"], left["height"])
        right_area = cls._area(right["width"], right["height"])
        if left_area and right_area and left_area != right_area:
            return 1 if left_area > right_area else -1
        if not left_area and not right_area:
            return cls._compare_known_size(left, right)
        if bool(left_area) != bool(right_area):
            return 1 if left_area else -1

        left_known = bool(left["width"] or left["height"])
        right_known = bool(right["width"] or right["height"])
        if left_known != right_known:
            return 1 if left_known else -1
        return 0

    @classmethod
    def _compare_known_size(cls, candidate: dict, current: dict) -> int:
        candidate_area = cls._area(candidate.get("width"), candidate.get("height"))
        current_area = cls._area(current.get("width"), current.get("height"))
        if candidate_area and current_area and candidate_area != current_area:
            return 1 if candidate_area > current_area else -1

        candidate_width = candidate.get("width")
        current_width = current.get("width")
        if (
            candidate_width
            and current_width
            and int(candidate_width) != int(current_width)
        ):
            return 1 if int(candidate_width) > int(current_width) else -1

        candidate_height = candidate.get("height")
        current_height = current.get("height")
        if (
            candidate_height
            and current_height
            and int(candidate_height) != int(current_height)
            and not candidate_area
            and not current_area
        ):
            return 1 if int(candidate_height) > int(current_height) else -1
        return 0

    @classmethod
    def _is_better_tiebreak(cls, candidate: dict, current: dict) -> bool:
        candidate_source = cls._source_priority(candidate.get("sources", set()))
        current_source = cls._source_priority(current.get("sources", set()))
        if candidate_source != current_source:
            return candidate_source > current_source

        candidate_secure = (
            1 if str(candidate.get("url", "")).startswith("https://") else 0
        )
        current_secure = 1 if str(current.get("url", "")).startswith("https://") else 0
        if candidate_secure != current_secure:
            return candidate_secure > current_secure

        candidate_clean = cls._url_looks_well_formed(candidate.get("url", ""))
        current_clean = cls._url_looks_well_formed(current.get("url", ""))
        if candidate_clean != current_clean:
            return candidate_clean

        return candidate.get("order", 0) < current.get("order", 0)

    @staticmethod
    def _url_looks_well_formed(url: str) -> bool:
        return str(url).count("?") <= 1

    @classmethod
    def _is_unsized_original(cls, candidate: dict) -> bool:
        if candidate.get("width") or candidate.get("height"):
            return False
        return not cls._url_has_size_transform(candidate.get("url", ""))

    @classmethod
    def _url_has_size_transform(cls, url: str) -> bool:
        decoded = cls._FOCAL_PATTERN.sub("", unquote(url or ""))
        if cls._extract_transform_dimensions(decoded) != (None, None):
            return True
        path = urlsplit(decoded).path
        if cls._WP_SIZE_SUFFIX_PATTERN.search(path):
            return True
        if cls._SIZE_CLASS_PATTERN.search(path) and not re.search(
            r"/(?:orig|original)/", path, re.IGNORECASE
        ):
            return True
        return False

    @classmethod
    def _score_candidate(cls, candidate: dict) -> tuple[int, int, int, int]:
        # Kept for compatibility with earlier diagnostics; selection no longer
        # ranks a single known side as a square.
        url = candidate.get("url", "")
        if cls._is_junk_url(url):
            return (-1, 0, 0, candidate.get("order", 0))

        width, height = cls._ensure_dimensions(candidate)
        area = cls._area(width, height) or 0
        source_priority = cls._source_priority(candidate.get("sources", set()))
        secure = 1 if url.startswith("https://") else 0
        order = -candidate.get("order", 0)
        return (area, source_priority, secure, order)

    @classmethod
    def _ensure_dimensions(cls, candidate: dict) -> tuple[Optional[int], Optional[int]]:
        declared_width = candidate.get("width")
        declared_height = candidate.get("height")
        transform_width, transform_height = cls._extract_transform_dimensions(
            candidate.get("url", "")
        )
        filename_dims = cls._extract_filename_dimensions(candidate.get("url", ""))

        width = transform_width or declared_width
        height = transform_height or declared_height
        if width is None and height is None and filename_dims:
            width, height = filename_dims
        elif width is None and filename_dims:
            width = filename_dims[0]
        elif height is None and filename_dims and transform_width is None:
            height = filename_dims[1]

        candidate["width"] = int(width) if width is not None else None
        candidate["height"] = int(height) if height is not None else None
        return candidate["width"], candidate["height"]

    @classmethod
    def _extract_dimensions_from_url(cls, url: str) -> Optional[tuple[int, int]]:
        width, height = cls._extract_transform_dimensions(url)
        if width and height:
            return width, height
        filename = cls._extract_filename_dimensions(url)
        if filename and filename[0] and filename[1]:
            return filename
        return None

    @classmethod
    def _extract_transform_dimensions(
        cls, url: str
    ) -> tuple[Optional[int], Optional[int]]:
        if not url:
            return None, None

        decoded = cls._FOCAL_PATTERN.sub("", unquote(url))
        width = height = None

        pair = cls._QUERY_PAIR_PATTERN.search(decoded)
        if pair:
            return int(pair.group(1)), int(pair.group(2))

        width = cls._find_query_dimension(cls._QUERY_WIDTH_PATTERN, decoded) or width
        height = cls._find_query_dimension(cls._QUERY_HEIGHT_PATTERN, decoded) or height
        width = cls._find_query_dimension(cls._RULE_WIDTH_PATTERN, decoded) or width
        height = cls._find_query_dimension(cls._RULE_HEIGHT_PATTERN, decoded) or height
        width = cls._find_query_dimension(cls._FORMAT_WIDTH_PATTERN, decoded) or width
        width = cls._find_query_dimension(cls._RESIZE_WIDTH_PATTERN, decoded) or width

        cloud_w = cls._CLOUDINARY_WIDTH_PATTERN.search(decoded)
        cloud_h = cls._CLOUDINARY_HEIGHT_PATTERN.search(decoded)
        if cloud_w:
            width = int(cloud_w.group(1))
        if cloud_h:
            height = int(cloud_h.group(1))

        thumbor = cls._THUMBOR_WIDTH_PATTERN.search(decoded)
        if thumbor and width is None:
            width = int(thumbor.group(1))

        at_quality = cls._AT_QUALITY_PATTERN.search(urlsplit(decoded).path)
        if at_quality and width is None:
            width = int(at_quality.group(1))

        rendition = cls._WIDTH_RENDITION_PATTERN.search(decoded)
        if rendition and width is None:
            width = int(rendition.group(1))

        px_thumb = cls._PX_THUMB_PATTERN.search(decoded)
        if px_thumb and width is None:
            width = int(px_thumb.group(1))

        return width, height

    @classmethod
    def _extract_filename_dimensions(cls, url: str) -> Optional[tuple[int, int]]:
        if not url:
            return None
        decoded = cls._FOCAL_PATTERN.sub("", unquote(url))
        matches = list(cls._DIMENSION_PATTERN.finditer(decoded))
        for match in reversed(matches):
            width = int(match.group("width"))
            height = int(match.group("height"))
            if width < 32 and height < 32:
                continue
            if height == 0:
                continue
            return width, height
        return None

    @staticmethod
    def _find_query_dimension(pattern: re.Pattern[str], url: str) -> Optional[int]:
        match = pattern.search(url)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                return None
        return None

    @classmethod
    def _image_identity(cls, url: str) -> str:
        if not url:
            return ""
        decoded = cls._FOCAL_PATTERN.sub("", unquote(url))
        parts = urlsplit(decoded)
        host = parts.netloc.lower()
        path = parts.path
        photon = re.match(r"^i\d+\.wp\.com$", host)
        if photon:
            first, _, rest = path.lstrip("/").partition("/")
            if "." in first and rest:
                host = first.lower()
                path = "/" + rest
        if "/smart/" in path:
            path = path.split("/smart/", 1)[-1]
            path = re.sub(r"^filters:[^/]*/", "", path)
        path = cls._SIZE_CLASS_PATTERN.sub("/@size/", path)
        path = cls._WP_SIZE_SUFFIX_PATTERN.sub("", path)
        path = re.sub(r"/(?:t_[^/]+|master/pass)/", "/", path, flags=re.IGNORECASE)
        path = re.sub(r"/\d+:\d+/", "/", path)
        path = re.sub(
            r"/[^/]*(?:w_\d{2,5}|h_\d{2,5}|e_[^/]+)[^/]*/",
            "/",
            path,
            flags=re.IGNORECASE,
        )
        path = re.sub(r"/\d{2,5}x\d{0,5}(?=/)", "/", path)
        path = re.sub(r"/{2,}", "/", path)
        path = re.sub(r"/\d{2,5}@\d{1,3}(?=\.[A-Za-z0-9]+$)", "/@quality", path)
        path = re.sub(r"/\d{2,5}w(?=/)", "/@width", path)
        path = re.sub(r"/\d{2,5}px-", "/@px-", path, flags=re.IGNORECASE)

        filename = path.rsplit("/", 1)[-1]
        stem, dot, ext = filename.partition(".")
        stem = cls._HASH_TIMESTAMP_PATTERN.sub("", stem)
        if dot:
            filename = f"{stem}.{ext}"
        else:
            filename = stem
        path = path[: -len(path.rsplit("/", 1)[-1])] + filename if path else filename

        query_items = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in cls._SIZE_QUERY_KEYS
        ]
        query = urlencode(query_items)
        return urlunsplit(("https", host, path, query, ""))
