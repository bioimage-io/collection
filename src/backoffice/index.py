"""Data models and functions for indexing the bioimage.io collection"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

try:
    import httpx
    from loguru import logger
    from pydantic import BaseModel, Field

    from backoffice._settings import settings
    from backoffice.compatibility import InitialSummary
    from backoffice.utils import (
        get_summary,
        get_summary_file_path,
        yaml,
    )
except ImportError as e:
    raise ImportError(
        "Missing dependencies. "
        "Please install `backoffice[dev]` to use backoffice.index."
    ) from e


from .utils_pure import get_report_path


class Node(BaseModel, frozen=True, extra="ignore"):
    pass


class ResponseItemVersion(Node, frozen=True):
    version: str
    comment: str | None
    created_at: datetime


class IndexItemVersion(Node, frozen=True):
    version: str
    comment: str | None = None
    created_at: datetime
    source: str
    sha256: str


class ResponseItem(Node, frozen=True):
    id: str
    versions: Sequence[ResponseItemVersion]
    type: str


class IndexItem(Node, frozen=True):
    id: str
    versions: Sequence[IndexItemVersion]
    type: str


class Response(Node, frozen=True):
    """Response from Hypha list endpoint"""

    items: list[ResponseItem]
    total: int
    offset: int
    limit: int


class Index(Node, frozen=True):
    items: list[IndexItem]
    total: int
    count_per_type: dict[str, int]
    timestamp: datetime = Field(default_factory=datetime.now)


def load_index(path: Path = Path("index.json")) -> Index:
    logger.info("loading index from {}", path)
    return Index.model_validate_json(path.read_text(encoding="utf-8"))


def create_index() -> Index:
    """Index the bioimage.io collection"""

    index_path = Path("index.json")
    if index_path.exists():
        index = load_index(index_path)
    else:
        url = f"{settings.hypha_base_url}/public/services/artifact-manager/list"

        def request(offset: int) -> Response:
            r = httpx.get(
                url,
                params={
                    "parent_id": "bioimage-io/bioimage.io",
                    "offset": offset,
                    "pagination": True,
                    "limit": 10000,
                },
                headers=settings.get_hypha_headers(),
                timeout=settings.http_timeout,
            )
            try:
                _ = r.raise_for_status()
            except Exception:
                logger.error(r.json())
                raise
            else:
                return Response.model_validate_json(r.content)

        items: list[ResponseItem] = []
        for page in range(100):
            response = request(len(items))
            logger.info("Page {}: {} entries", page, len(response.items))
            items.extend(response.items)
            if response.total <= len(items):
                if response.total != len(items):
                    logger.error(
                        "response.total {} != len(items) {}", response.total, len(items)
                    )
                break

        index_items: list[IndexItem] = []
        for item in items:
            domain, item_id_wo_domain = item.id.split("/", 1)
            try:
                item_id = item.id
                item_type = item.type
                versions: list[IndexItemVersion] = []
                for v in item.versions:
                    bioimageio_yaml_base_url = f"{settings.hypha_base_url}/{domain}/artifacts/{item_id_wo_domain}/files/{{bioimageio_yaml}}?version={v.version}"

                    def get_bioimageio_yaml_url(
                        base_url: str, bioimageio_yaml: str
                    ) -> str:
                        return base_url.format(bioimageio_yaml=bioimageio_yaml)

                    url = get_bioimageio_yaml_url(
                        bioimageio_yaml_base_url, "bioimageio.yaml"
                    )
                    try:
                        sha256 = _initialize_report_directory(item, v, url)
                    except Exception:
                        url = get_bioimageio_yaml_url(
                            bioimageio_yaml_base_url, "rdf.yaml"
                        )
                        sha256 = _initialize_report_directory(item, v, url)

                    versions.append(
                        IndexItemVersion(
                            version=v.version,
                            comment=v.comment,
                            created_at=v.created_at,
                            source=url,
                            sha256=sha256,
                        )
                    )
                index_items.append(
                    IndexItem(id=item_id, versions=versions, type=item_type)
                )
            except Exception as e:
                logger.error(
                    "Error processing index item {}: {}. Skipping this item.",
                    item,
                    str(e),
                )

        index_of_curated_url = "https://raw.githubusercontent.com/bioimage-io/curated/refs/heads/main/index.json"
        try:
            r = httpx.get(
                index_of_curated_url,
                follow_redirects=True,
                timeout=settings.http_timeout,
            )
            _ = r.raise_for_status()
            index_of_curated = Index.model_validate_json(r.content)

            index_items.extend(index_of_curated.items)
        except Exception as e:
            logger.error(
                "Error fetching curated models from {}: {}. Skipping curated models.",
                index_of_curated_url,
                str(e),
            )

        count_per_type = defaultdict[str, int](int)
        for item in index_items:
            count_per_type[item.type] += 1

        index = Index(
            items=index_items,
            total=len(index_items),
            count_per_type=dict(count_per_type),
        )

        json_dict = index.model_dump(mode="json")
        with index_path.open("wt", encoding="utf-8") as f:
            json.dump(json_dict, f, indent=4, sort_keys=True, ensure_ascii=False)
        # TODO: use .model_dump_json once it supports 'sort_keys' argument for a potential speed gain
        # _ = index_path.write_text(index.model_dump_json(indent=4), encoding="utf-8")

        logger.info("saved index to {}", index_path)

    logger.info(
        "loaded index with {} ids and {} versions",
        len(index.items),
        sum(len(item.versions) for item in index.items),
    )
    return index


def _initialize_report_directory(
    item: ResponseItem, v: ResponseItemVersion, url: str
) -> str:
    """Initialize the report directory for an item version.

    Returns sha256 of the rdf.yaml file."""
    report_path = get_report_path(item.id, v.version)
    r = httpx.get(url, follow_redirects=True, timeout=settings.http_timeout)
    _ = r.raise_for_status()
    data = r.content
    sha256 = hashlib.sha256(data).hexdigest()

    summary = get_summary(item.id, v.version)
    existing_sha256 = summary.rdf_yaml_sha256
    if existing_sha256 == sha256:
        logger.info(
            "Found existing summary for {}/{} with matching RDF SHA-256: {}",
            item.id,
            v.version,
            sha256,
        )
        return sha256
    else:
        if existing_sha256:
            logger.warning(
                "Found existing summary for {}/{} with different RDF SHA-256: {} != {}. deleting and replacing...",
                item.id,
                v.version,
                existing_sha256,
                sha256,
            )
        if report_path.exists():
            shutil.rmtree(report_path)

    report_path.mkdir(parents=True, exist_ok=True)
    try:
        rdf_content = yaml.load(data)
    except Exception as e:
        rdf_content = {"error": str(e)}

    summary = InitialSummary(
        rdf_content=rdf_content,
        rdf_yaml_sha256=sha256,
        status="untested",
    )
    summary_path = get_summary_file_path(item.id, v.version)
    _ = summary_path.write_text(summary.model_dump_json(indent=4), encoding="utf-8")
    logger.info("Initialized report directory {}", report_path)
    return sha256


if __name__ == "__main__":
    _ = create_index()
