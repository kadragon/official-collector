"""
Dialog handler module for official document automation.
Coordinates reception, approval, and flow state using confirmation-window readers.
"""

# Trace: #135, #137, #140, #145

from enum import StrEnum
from typing import Any, Callable, NamedTuple
from pywinauto.findwindows import ElementNotFoundError, ElementAmbiguousError
from pywinauto.uia_defines import IUIA, NoPatternInterfaceError
from pywinauto.uia_element_info import UIAElementInfo

from config import TimeoutConfig, UIConfig
from utils.error_handler import setup_logger
from utils.rpa_errors import COMError, RPA_ERRORS
from utils.performance_logger import log_execution_time
from utils.wait_helpers import wait_for_ui_settle
from services.confirm_dialog_reader import ConfirmDialogReader
from dialogs.dialog_classifier import DialogClassifier, DialogAction

logger = setup_logger(__name__)


class DocumentFlowState(StrEnum):
    """문서 처리 흐름 상태를 나타내는 열거형"""

    CONTINUE = "continue"  # 다음 문서 처리 계속
    EXIT = "exit"  # 처리 종료
    UNKNOWN = "unknown"  # 알 수 없는 상태


class FollowupContinuation(NamedTuple):
    """Retained UIA wrapper for the prompt shown before operator consent."""

    dialog: Any


class DialogHandler(ConfirmDialogReader):
    """Manages dialog detection, analysis, and flow state for the automation system."""

    def __init__(self, dlg: Any, dialog_classifier: DialogClassifier) -> None:
        """
        Initialize the DialogHandler.

        Args:
            dlg: Main dialog window reference
            dialog_classifier: DialogClassifier instance for dialog action classification
        """
        super().__init__(dlg)
        self.dialog_classifier = dialog_classifier

    def check_document_flow_state(self) -> DocumentFlowState:
        """
        현재 문서 처리 흐름 상태를 확인합니다.

        Returns:
            str: 현재 문서 처리 상태 (CONTINUE, EXIT, UNKNOWN)
        """
        try:
            # 확인 창이 존재하는지 확인
            confirm_window = self.dlg.child_window(title="확인", control_type="Window")
            if not confirm_window.exists():
                return DocumentFlowState.CONTINUE

            flow_question = self._read_flow_question(confirm_window.wrapper_object())
            if flow_question != DocumentFlowState.UNKNOWN:
                return flow_question

            # Preserve the diagnostic reader for other dialog actions.
            window_text = self.get_confirm_dialog_text()
            action = self.dialog_classifier.classify_dialog_action(window_text)

            if action == DialogAction.UNKNOWN and (
                window_text.strip() == "확인" or not window_text.strip()
            ):
                # 텍스트를 충분히 읽지 못한 경우, 더 자세히 분석
                logger.warning(
                    "대화상자 텍스트가 불완전합니다. 더 상세한 분석을 시도합니다."
                )
                detailed_text = self.get_detailed_dialog_text()
                if detailed_text:
                    logger.info("상세 텍스트 발견: '%s'", detailed_text)
                    action = self.dialog_classifier.classify_dialog_action(
                        detailed_text
                    )

                if action == DialogAction.UNKNOWN:
                    logger.warning("대화상자 내용을 판단할 수 없습니다")
                    return DocumentFlowState.UNKNOWN

            # DialogAction을 DocumentFlowState로 변환
            if action == DialogAction.EXIT:
                flow_state = DocumentFlowState.EXIT
            elif action in (
                DialogAction.CONTINUE,
                DialogAction.APPROVE,
                DialogAction.CANCEL_APPROVE,
            ):
                flow_state = DocumentFlowState.CONTINUE
            else:
                flow_state = DocumentFlowState.UNKNOWN

            # 로깅
            action_descriptions = {
                DialogAction.CONTINUE: "다음 문서 처리 대화상자 감지",
                DialogAction.EXIT: "종료 확인 대화상자 감지",
                DialogAction.APPROVE: "결재 진행 확인 대화상자 감지",
                DialogAction.CANCEL_APPROVE: "취소 결재 확인 대화상자 감지",
                DialogAction.UNKNOWN: "알 수 없는 확인 대화상자",
            }

            logger.info(action_descriptions.get(action, f"알 수 없는 액션: {action}"))
            return flow_state

        except (AttributeError, RuntimeError, ElementNotFoundError) as e:
            logger.debug("문서 흐름 상태 확인 중 예외: %s", e)
            return DocumentFlowState.CONTINUE
        except RPA_ERRORS as e:
            logger.warning("문서 흐름 상태 확인 실패: %s", e)
            return DocumentFlowState.UNKNOWN

    def handle_document_flow_dialog(
        self,
        state: str,
        click_button: Callable[[str, Any], bool],
        wait_for_condition: Callable[..., bool],
        auto_continue: bool,
        *,
        confirm: bool = True,
        followup: FollowupContinuation | None = None,
    ) -> bool | DocumentFlowState | FollowupContinuation:
        """Confirm the requested prompt and report when another prompt is pending."""
        dialog = self.dlg.child_window(title="확인", control_type="Window")
        if not dialog.exists():
            return followup is None and confirm and state == DocumentFlowState.CONTINUE
        original = dialog.wrapper_object()
        if followup is not None:
            retained = followup.dialog
            # UIA runtime IDs can be reused. Element-info equality uses CompareElements.
            if (
                not retained.is_visible()
                or original.element_info != retained.element_info
            ):
                logger.warning("Flow dialog changed while awaiting operator input")
                return False
            original = retained
        original_id = original.element_info.runtime_id
        action = self._read_flow_question(original)
        if state == DocumentFlowState.EXIT:
            if confirm and action == DocumentFlowState.EXIT:
                click_button("confirm", original)
            return False
        if state != DocumentFlowState.CONTINUE or action != DocumentFlowState.CONTINUE:
            logger.warning("Refusing unexpected flow prompt: %s", action)
            return False
        if not confirm:
            click_button("cancel", original)
            return False

        previous_title = self.dlg.window_text()
        logger.info("Continuing to next document (automatic=%s)", auto_continue)
        if not click_button("confirm", original):
            return False
        outcome: bool | DocumentFlowState | FollowupContinuation = False

        def observe_transition() -> bool:
            nonlocal outcome
            outcome = self._next_document_outcome(dialog, original_id, previous_title)
            return bool(outcome)

        if not wait_for_condition(
            observe_transition, timeout=TimeoutConfig.NEXT_DOCUMENT_WAIT
        ):
            logger.warning("Next document did not finish loading: %s", previous_title)
            return False
        return outcome

    def _read_flow_question(self, dialog: Any) -> DocumentFlowState:
        """Classify only verified complete flow question bodies."""
        text = " ".join(self.get_quick_dialog_text(dialog).split())
        if text not in UIConfig.RECEPTION_RESULT_MESSAGES:
            return DocumentFlowState.UNKNOWN
        if text.endswith(UIConfig.DOCUMENT_EXIT_QUESTION):
            return DocumentFlowState.EXIT
        return DocumentFlowState.CONTINUE

    def _next_document_outcome(
        self, dialog: Any, original_id: Any, previous_title: str
    ) -> bool | DocumentFlowState | FollowupContinuation:
        """Distinguish document readiness from a known modal follow-up."""
        if dialog.exists():
            current = dialog.wrapper_object()
            action = self._read_flow_question(current)
            if action == DocumentFlowState.EXIT:
                return action
            if action != DocumentFlowState.CONTINUE or not original_id:
                return False
            current_id = current.element_info.runtime_id
            if not current_id or current_id == original_id:
                return False
            title = self.dlg.window_text()
            if not title.strip() or title == previous_title:
                return False
            return FollowupContinuation(current)
        title = self.dlg.window_text()
        return bool(title.strip() and title != previous_title and self.dlg.is_enabled())

    @log_execution_time(logger)
    def _confirm_known_reception_body(
        self, expected: str, timeout: float, wait_for_condition: Callable
    ) -> bool:
        """Read the complete body and click only its original matching wrapper."""
        observed_text = ""
        matching_dialog = None
        try:
            scope = self.dlg.wrapper_object()
        except (
            ElementNotFoundError,
            ElementAmbiguousError,
            AttributeError,
            RuntimeError,
            OSError,
            COMError,
            IndexError,
            ValueError,
            NoPatternInterfaceError,
        ) as error:
            logger.warning("Reception window unavailable: %s", error)
            return False

        def ready() -> bool:
            nonlocal observed_text, matching_dialog
            try:
                dialogs = scope.descendants(
                    title=UIConfig.CONFIRM_BUTTON, control_type="Window"
                )
                if len(dialogs) != 1:
                    return False
                candidate = dialogs[0]
                observed_text = self.get_quick_dialog_text(candidate)
                if not observed_text.strip():
                    observed_text = self.get_detailed_dialog_text(candidate)
                if observed_text.strip() != expected:
                    return False
                matching_dialog = candidate
                return True
            except (
                ElementNotFoundError,
                ElementAmbiguousError,
                AttributeError,
                RuntimeError,
                OSError,
                COMError,
                IndexError,
                ValueError,
                NoPatternInterfaceError,
            ) as error:
                logger.debug("Reception confirmation read failed: %s", error)
                return False

        if (
            not wait_for_condition(
                ready, timeout=timeout, interval=TimeoutConfig.CONDITION_WAIT_INTERVAL
            )
            or matching_dialog is None
        ):
            logger.warning(
                "Reception confirmation unverified: observed=%r", observed_text
            )
            return False
        try:
            buttons = [
                button
                for button in matching_dialog.descendants(
                    title=UIConfig.CONFIRM_BUTTON, control_type="Button"
                )
                if button.is_visible() and button.is_enabled()
            ]
            if len(buttons) != 1:
                logger.warning("Reception confirmation button is missing or ambiguous")
                return False
            buttons[0].click()
        except (
            ElementNotFoundError,
            ElementAmbiguousError,
            AttributeError,
            RuntimeError,
            OSError,
            COMError,
            IndexError,
            ValueError,
            NoPatternInterfaceError,
        ) as error:
            logger.warning("Reception confirmation click failed: %s", error)
            return False
        logger.info("Reception confirmation clicked: %s", observed_text)
        return True

    @log_execution_time(logger)
    def handle_reception_confirmation(
        self, wait_for_condition_callback: Callable
    ) -> bool:
        """Confirm only the known reception question, using the body fast pass."""
        return bool(
            self._confirm_known_reception_body(
                UIConfig.RECEPTION_CONFIRM_MESSAGE,
                TimeoutConfig.RECEPTION_CONFIRMATION,
                wait_for_condition_callback,
            )
        )

    @log_execution_time(logger)
    def handle_circulation_completion(
        self, wait_for_condition_callback: Callable
    ) -> bool:
        """Acknowledge only the known circulation completion body."""
        return bool(
            self._confirm_known_reception_body(
                UIConfig.CIRCULATION_COMPLETION_MESSAGE,
                TimeoutConfig.CIRCULATION_COMPLETION,
                wait_for_condition_callback,
            )
        )

    @log_execution_time(logger)
    def handle_reception_result(self, wait_for_condition_callback: Callable) -> bool:
        """Observe a complete known next/exit body without dismissing its load guard."""
        observed_text = ""
        try:
            scope = self.dlg.wrapper_object()
        except (
            ElementNotFoundError,
            ElementAmbiguousError,
            AttributeError,
            RuntimeError,
            OSError,
            COMError,
            IndexError,
            ValueError,
            NoPatternInterfaceError,
        ) as error:
            logger.warning("Reception result scope unavailable: %s", error)
            return False

        def result_ready() -> bool:
            nonlocal observed_text
            try:
                dialogs = scope.descendants(
                    title=UIConfig.CONFIRM_BUTTON, control_type="Window"
                )
                if len(dialogs) != 1:
                    return False
                window = dialogs[0]
                observed_text = self.get_quick_dialog_text(window)
                if (
                    not observed_text.strip()
                    or observed_text.strip() == UIConfig.CONFIRM_BUTTON
                ):
                    observed_text = self.get_detailed_dialog_text(window)
                return (
                    " ".join(observed_text.split())
                    in UIConfig.RECEPTION_RESULT_MESSAGES
                )
            except (
                ElementNotFoundError,
                ElementAmbiguousError,
                AttributeError,
                RuntimeError,
                OSError,
                COMError,
                IndexError,
                ValueError,
                NoPatternInterfaceError,
            ) as error:
                logger.debug("Reception result read failed: %s", error)
                return False

        if not wait_for_condition_callback(
            result_ready,
            timeout=TimeoutConfig.REVIEW_RESULT_WAIT,
            interval=TimeoutConfig.CONDITION_WAIT_INTERVAL,
        ):
            logger.warning("Reception result unverified: observed=%r", observed_text)
            return False
        logger.info("Verified reception result: %s", observed_text)
        return True

    @log_execution_time(logger)
    def handle_approval_confirmation(
        self, wait_for_condition_callback: Callable, handle_confirm_callback: Callable
    ) -> None:
        """
        '결재를 진행하시겠습니까?' 확인 대화상자를 처리합니다.

        Args:
            wait_for_condition_callback: 조건 대기 콜백 함수
            handle_confirm_callback: 확인 대화상자 처리 콜백 함수
        """
        # 더 정확하고 빠른 대화상자 식별: 특정 Static 텍스트로 직접 확인
        approval_dialog_appeared = wait_for_condition_callback(
            lambda: (
                self.dlg.child_window(title="확인", control_type="Window").exists()
                and self.dlg.child_window(
                    title="결재를 진행하시겠습니까?", class_name="Static"
                ).exists()
            ),
            timeout=TimeoutConfig.APPROVAL_CONFIRMATION,
            interval=TimeoutConfig.CONDITION_WAIT_INTERVAL,
        )

        if approval_dialog_appeared:
            logger.info("결재 진행 확인 대화상자 감지 - 확인 버튼 클릭")
            # 정확한 메시지가 확인되었으므로 즉시 확인 버튼 클릭
            confirm_dialog = self.dlg.child_window(title="확인", control_type="Window")
            confirm_button = confirm_dialog.child_window(
                title="확인", class_name="Button"
            )
            confirm_button.click()
            logger.debug("결재 진행 확인 완료")
        else:
            # 백업: 일반적인 확인 대화상자가 있는지 확인
            general_dialog_appeared = wait_for_condition_callback(
                lambda: self.dlg.child_window(
                    title="확인", control_type="Window"
                ).exists(),
                timeout=TimeoutConfig.APPROVAL_CONFIRMATION_BACKUP,
            )
            if general_dialog_appeared:
                confirm_dialog = self.dlg.child_window(
                    title="확인", control_type="Window"
                )
                dialog_text = self.analyze_dialog_content(confirm_dialog)
                logger.info("결재 확인 대화상자 텍스트: '%s'", dialog_text)

                # 결재 진행 확인 패턴 체크
                if "결재를 진행하시겠습니까" in dialog_text:
                    logger.info("결재 진행 확인 대화상자 감지 - 확인 버튼 클릭")
                    handle_confirm_callback()
                else:
                    # 기존 분류기도 사용
                    action = self.dialog_classifier.classify_dialog_action(dialog_text)
                    if action == DialogAction.APPROVE:
                        logger.info("결재 진행 확인 대화상자 감지 - 확인 버튼 클릭")
                    else:
                        logger.warning("예상하지 못한 확인 대화상자: %s", dialog_text)
                    handle_confirm_callback()
            else:
                logger.info("결재 진행 확인 대화상자가 나타나지 않음")

    def submit_reviewed_approval(
        self, click_approval: Callable[[], bool], wait_for_condition: Callable
    ) -> bool:
        """Require a new result window after submitting or confirming approval."""
        scope = self.dlg.wrapper_object()
        before_submit = set(self._review_windows(scope))
        if not click_approval():
            return False
        prompt = self._wait_for_new_review_window(
            scope,
            before_submit,
            (UIConfig.REVIEW_APPROVAL_QUESTION, *UIConfig.REVIEW_RESULT_MESSAGES),
            TimeoutConfig.REVIEW_CONFIRMATION_WAIT,
            wait_for_condition,
        )
        if prompt is None:
            return False
        window_id, dialog, body = prompt
        if body != UIConfig.REVIEW_APPROVAL_QUESTION:
            return True
        buttons = [
            button
            for button in dialog.descendants(
                title=UIConfig.CONFIRM_BUTTON, control_type="Button"
            )
            if button.is_visible() and button.is_enabled()
        ]
        if len(buttons) != 1:
            logger.warning("Reviewed approval confirmation button missing or ambiguous")
            return False

        before_confirm = self._review_windows(scope)
        visible_ids = [
            candidate_id
            for candidate_id, candidate in before_confirm.items()
            if candidate.is_visible()
        ]
        if visible_ids != [window_id] or not dialog.is_visible():
            logger.warning("Reviewed approval confirmation changed before clicking")
            return False
        buttons[0].click()
        return (
            self._wait_for_new_review_window(
                scope,
                before_submit | set(before_confirm),
                (
                    *UIConfig.REVIEW_RESULT_MESSAGES,
                    UIConfig.APPROVAL_COMPLETION_MESSAGE,
                ),
                TimeoutConfig.REVIEW_RESULT_WAIT,
                wait_for_condition,
            )
            is not None
        )

    def _review_windows(self, scope: Any) -> dict[tuple[int, ...], Any]:
        """Snapshot confirmation window identities, including hidden windows."""
        uia = IUIA()
        condition = uia.build_condition(
            title=UIConfig.CONFIRM_BUTTON, control_type="Window"
        )
        # pywinauto's descendants() can return an empty list after a COM error.
        elements = scope.element_info.element.FindAll(
            uia.tree_scope["descendants"], condition
        )
        windows = {}
        for index in range(elements.Length):
            element = UIAElementInfo(elements.GetElement(index))
            runtime_id = element.runtime_id
            if not runtime_id:
                raise RuntimeError("Unable to identify a reviewed approval window")
            windows[tuple(runtime_id)] = scope.backend.generic_wrapper_class(element)
        return windows

    def _wait_for_new_review_window(
        self,
        scope: Any,
        existing_ids: set[tuple[int, ...]],
        expected_bodies: tuple[str, ...],
        timeout: float,
        wait_for_condition: Callable,
    ) -> tuple[tuple[int, ...], Any, str] | None:
        """Read a single new visible window and retain the wrapper that matched."""
        observed_text = ""
        match = None

        def ready() -> bool:
            nonlocal match, observed_text
            visible = [
                (window_id, dialog)
                for window_id, dialog in self._review_windows(scope).items()
                if dialog.is_visible()
            ]
            if len(visible) != 1:
                return False
            window_id, dialog = visible[0]
            if window_id in existing_ids:
                return False
            observed_text = self.get_quick_dialog_text(dialog)
            body = " ".join(observed_text.split())
            if body not in expected_bodies:
                return False
            match = (window_id, dialog, body)
            return True

        if not wait_for_condition(ready, timeout=timeout):
            logger.warning(
                "No new verified reviewed approval window: observed=%r", observed_text
            )
            return None
        return match

    @log_execution_time(logger)
    def handle_approval_result(self, click_confirm_callback: Callable) -> bool:
        """Confirm only a complete known body and report whether it was handled."""
        wait_for_ui_settle(TimeoutConfig.MINIMAL_DELAY)
        try:
            scope = self.dlg.wrapper_object()
            dialogs = scope.descendants(
                title=UIConfig.CONFIRM_BUTTON, control_type="Window"
            )
            if len(dialogs) != 1:
                logger.warning("Approval result dialog missing or ambiguous")
                return False
            dialog = dialogs[0]
            text = self.get_quick_dialog_text(dialog)
            if " ".join(text.split()) not in UIConfig.APPROVAL_RESULT_MESSAGES:
                logger.warning("Approval result body unverified: %r", text)
                return False
            return click_confirm_callback(dialog) is not False
        except (
            ElementNotFoundError,
            ElementAmbiguousError,
            AttributeError,
            RuntimeError,
            OSError,
            COMError,
            IndexError,
            ValueError,
            NoPatternInterfaceError,
        ) as error:
            logger.warning("Approval result handling failed: %s", error)
            return False
