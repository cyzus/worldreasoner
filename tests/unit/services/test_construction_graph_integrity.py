"""Integrity checks for construction graph evidence materialization."""

import pytest

from src.core.database import GenericDatabase
from src.domain.models import ArticleQualityRecord, QualityStatus
from src.services.construction_graph_service import ConstructionGraphService
from src.services.pipeline_artifact_service import ArtifactValidationError


def test_article_alias_rejects_quality_record_for_missing_article(tmp_path) -> None:
    db = GenericDatabase(str(tmp_path / "construction.db"))
    db.create_table(ArticleQualityRecord)
    quality = ArticleQualityRecord(
        article_id="article-missing",
        dataset_version="v2.0",
        original_content_hash="original",
        normalized_content_hash="normalized",
        normalized_content="A normalized article body long enough for testing.",
        status=QualityStatus.COMPLETE,
        normalizer_version="test",
    )
    db.save(ArticleQualityRecord, quality)
    service = ConstructionGraphService(db)

    with pytest.raises(
        ArtifactValidationError,
        match="missing_evidence_article:article-missing",
    ):
        service._quality_versions_to_articles({"A01": quality.id})
