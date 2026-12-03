# Trace: #135, #145, #148
"""Queue verified reception and task-card mappings for batched persistence."""

import sqlite3
from typing import Any, List, Optional, Tuple, Union

from httpx import HTTPError
from postgrest.exceptions import APIError

from services.local_vector_service import LocalVectorService
from services.supabase_service import SupabaseService
from utils.error_handler import setup_logger
from utils.performance_logger import log_execution_time
from utils.text_utils import clean_document_title

logger = setup_logger(__name__)

UPDATE_ERRORS = (APIError, HTTPError, sqlite3.Error, OSError, RuntimeError, ValueError)


class DocumentUpdateQueue:
    """Keep the latest mapping per title and retain failed writes for retry."""

    def __init__(
        self, supabase_service: Union[SupabaseService, LocalVectorService]
    ) -> None:
        self.supabase_service = supabase_service
        self.pending_reception_updates: list[dict[str, Any]] = []
        self.pending_card_updates: list[dict[str, Any]] = []

    def discard_card_update(self, title: str) -> None:
        """Do not learn a card for a document whose completion was unverified."""
        self.pending_card_updates = [
            r for r in self.pending_card_updates if r["title"] != title
        ]

    def discard_reception_update(self, title: str) -> None:
        """Do not learn a handler when live approval-line application failed."""
        processed_title = clean_document_title(title)
        self.pending_reception_updates = [
            update
            for update in self.pending_reception_updates
            if update["title"] != processed_title
        ]

    # ============================================================================
    # 배치 업데이트 메서드들
    # ============================================================================

    def _queue_reception_update(
        self,
        title: str,
        approval: str,
        shared: Any,
        embedding: Optional[List[float]] = None,
    ) -> None:
        """접수 문서 업데이트를 큐에 추가 (임베딩 포함)"""
        self.pending_reception_updates.append(
            {
                "title": title,
                "approval": approval,
                "shared": shared,
                "embedding": embedding,
            }
        )
        logger.debug("접수 문서 업데이트 큐에 추가: %s", title)

    def _queue_card_update(
        self, title: str, card_name: str, embedding: Optional[List[float]] = None
    ) -> None:
        """과제 카드 업데이트를 큐에 추가 (임베딩 포함)"""
        self.pending_card_updates.append(
            {"title": title, "card_name": card_name, "embedding": embedding}
        )
        logger.debug("과제 카드 업데이트 큐에 추가: %s", title)

    @log_execution_time(logger)
    def flush_pending_updates(self) -> None:
        """
        대기 중인 모든 업데이트를 Supabase에 일괄 업로드합니다.

        Upstream deduplication을 수행하여 동일한 title에 대한 중복 업데이트를
        제거하고 가장 최근 값만 유지합니다.
        """
        reception_count_original = len(self.pending_reception_updates)
        card_count_original = len(self.pending_card_updates)

        if reception_count_original == 0 and card_count_original == 0:
            logger.debug("대기 중인 업데이트가 없습니다.")
            return

        logger.info(
            "배치 업데이트 시작 (deduplication 전) - 접수 문서: %d개, 과제 카드: %d개",
            reception_count_original,
            card_count_original,
        )

        # Deduplication: 동일한 title의 경우 가장 최근 값만 유지
        deduplicated_receptions = self._deduplicate_updates(
            self.pending_reception_updates, key="title"
        )
        deduplicated_cards = self._deduplicate_updates(
            self.pending_card_updates, key="title"
        )

        reception_count = len(deduplicated_receptions)
        card_count = len(deduplicated_cards)

        if reception_count < reception_count_original:
            logger.info(
                "접수 문서 중복 제거: %d개 → %d개 (중복 %d개 제거)",
                reception_count_original,
                reception_count,
                reception_count_original - reception_count,
            )

        if card_count < card_count_original:
            logger.info(
                "과제 카드 중복 제거: %d개 → %d개 (중복 %d개 제거)",
                card_count_original,
                card_count,
                card_count_original - card_count,
            )

        # 접수 문서 배치 업데이트 (임베딩 재사용)
        success_count = 0
        failed_receptions = []
        for update in deduplicated_receptions:
            try:
                # 임베딩이 있으면 재사용, 없으면 기존 메서드 사용
                if update.get("embedding") is not None:
                    saved = self.supabase_service.upsert_reception_with_embedding(
                        update["title"],
                        update["approval"],
                        update["shared"],
                        update["embedding"],
                    )
                else:
                    saved = self.supabase_service.upsert_reception_embedding(
                        update["title"], update["approval"], update["shared"]
                    )
                if saved:
                    success_count += 1
                else:
                    failed_receptions.append(update)
                    logger.warning(
                        "Reception memory save rejected: %s", update["title"]
                    )
            except UPDATE_ERRORS as e:
                failed_receptions.append(update)
                logger.error(
                    "접수 문서 배치 업데이트 실패: %s - %s", update["title"], str(e)
                )

        logger.info(
            "접수 문서 배치 업데이트 완료: %d/%d", success_count, reception_count
        )

        # 과제 카드 배치 업데이트 (임베딩 재사용)
        success_count = 0
        failed_cards = []
        for update in deduplicated_cards:
            try:
                # 임베딩이 있으면 재사용, 없으면 기존 메서드 사용
                if update.get("embedding") is not None:
                    saved = self.supabase_service.upsert_card_with_embedding(
                        update["title"], update["card_name"], update["embedding"]
                    )
                else:
                    saved = self.supabase_service.upsert_card_embedding(
                        update["title"], update["card_name"]
                    )
                if saved:
                    success_count += 1
                else:
                    failed_cards.append(update)
                    logger.warning("Card memory save rejected: %s", update["title"])
            except UPDATE_ERRORS as e:
                failed_cards.append(update)
                logger.error(
                    "과제 카드 배치 업데이트 실패: %s - %s", update["title"], str(e)
                )

        logger.info("과제 카드 배치 업데이트 완료: %d/%d", success_count, card_count)

        # Retain only failed latest mappings for the next flush in this process.
        self.pending_reception_updates = failed_receptions
        self.pending_card_updates = failed_cards

        logger.info(
            "Memory flush finished; retained failures: %d receptions, %d cards",
            len(failed_receptions),
            len(failed_cards),
        )

    def _deduplicate_updates(
        self, updates: list[dict[str, Any]], key: str
    ) -> list[dict[str, Any]]:
        """
        업데이트 리스트를 중복 제거합니다.

        동일한 키 값을 가진 항목이 여러 개 있을 경우, 가장 마지막(최근) 항목만 유지합니다.

        Args:
            updates: 업데이트 리스트
            key: 중복 제거에 사용할 키

        Returns:
            list[dict[str, Any]]: 중복 제거된 업데이트 리스트
        """
        seen = {}
        for idx, update in enumerate(updates):
            key_value = update.get(key)
            if key_value:
                # 동일한 키의 경우 가장 마지막 인덱스 저장 (최신 값 우선)
                seen[key_value] = idx

        # seen에 있는 인덱스만 유지
        deduplicated = [updates[idx] for idx in sorted(seen.values())]
        return deduplicated

    def get_pending_updates_count(self) -> Tuple[int, int]:
        """대기 중인 업데이트 개수 반환 (접수 문서, 과제 카드)"""
        return len(self.pending_reception_updates), len(self.pending_card_updates)
