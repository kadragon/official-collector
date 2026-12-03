"""
Button controller module for official document automation.
Handles all button click operations with unified logic.
"""

# Trace: #140, #146

from typing import Any
from pywinauto import keyboard
from pywinauto.findwindows import ElementNotFoundError

from config import UIConfig, TimeoutConfig
from utils.error_handler import setup_logger
from utils.rpa_errors import RPA_ERRORS
from utils.wait_helpers import wait_for_ui_settle

logger = setup_logger(__name__)


class ButtonController:
    """Manages button click operations for the official document automation system."""

    def __init__(self, dlg: Any) -> None:
        """
        Initialize the ButtonController.

        Args:
            dlg: Main dialog window reference
        """
        self.dlg = dlg

    def _try_click_button(
        self,
        button_patterns: list,
        button_type: str,
        target_dialog: Any,
        click_method: str,
    ) -> bool:
        """
        버튼 패턴을 순회하며 클릭을 시도하는 헬퍼 메서드.

        Args:
            button_patterns: 시도할 버튼 패턴 리스트 [(title, class_name), ...]
            button_type: 버튼 유형 ("confirm" 또는 "cancel")
            target_dialog: 대상 대화상자 객체
            click_method: 사용할 클릭 메서드 ("click_input" 또는 "click")

        Returns:
            bool: 클릭 성공 여부
        """
        for title, class_name in button_patterns:
            # 먼저 대화상자에서 찾기
            if target_dialog:
                try:
                    button = target_dialog.child_window(
                        title=title, class_name=class_name
                    )
                    if button.exists() and button.is_enabled():
                        if click_method == "click_input":
                            button.click_input()
                        else:
                            button.click()
                        logger.debug(
                            "%s 버튼 %s() 완료 (대화상자, 버튼: %s)",
                            button_type,
                            click_method,
                            title,
                        )
                        return True
                except Exception as e:
                    logger.debug(
                        "대화상자에서 %s() 실패 (%s/%s): %s",
                        click_method,
                        button_type,
                        title,
                        e,
                    )

            # 메인 다이얼로그에서도 시도
            try:
                button = self.dlg.child_window(title=title, class_name=class_name)
                if button.exists() and button.is_enabled():
                    if click_method == "click_input":
                        button.click_input()
                    else:
                        button.click()
                    logger.debug(
                        "메인 창에서 %s 버튼 %s() 완료 (버튼: %s)",
                        button_type,
                        click_method,
                        title,
                    )
                    return True
            except Exception as e:
                logger.debug(
                    "메인 창에서 %s() 실패 (%s/%s): %s",
                    click_method,
                    button_type,
                    title,
                    e,
                )

        return False

    def click_dialog_button_unified(
        self, button_type: str = "confirm", confirm_dialog: Any = None
    ) -> bool:
        """
        대화상자에서 버튼을 클릭하는 통합 메서드 - 성능 최적화 버전.

        전략: 키보드 우선 → click_input() → click() 순서로 시도
        - 키보드 입력: 가장 빠름 (blocking 없음)
        - click_input(): 빠름 (마우스 시뮬레이션)
        - click(): 느림 (wait for idle)

        Args:
            button_type: 클릭할 버튼 유형 ("confirm" 또는 "cancel")
            confirm_dialog: 특정 대화상자 객체 (None이면 자동 탐색)

        Returns:
            bool: 버튼 클릭 성공 여부
        """
        # 대화상자 확인
        target_dialog = confirm_dialog
        if target_dialog is None:
            try:
                target_dialog = self.dlg.child_window(
                    title="확인", control_type="Window"
                )
                if not target_dialog.exists():
                    logger.debug("확인 창이 존재하지 않음 - 버튼 클릭 시도 생략")
                    return True  # 창이 없으면 성공으로 간주
            except Exception as e:
                logger.debug("확인 창 존재 여부 확인 실패: %s", e)
                return True

        # 전략 1: 키보드 입력 우선 (가장 빠름 - blocking 없음)
        try:
            # 대화상자에 포커스 설정 (안정성 확보)
            if target_dialog:
                target_dialog.set_focus()
                wait_for_ui_settle(TimeoutConfig.FOCUS_SETTLE_DELAY)

            # 키 전송
            if button_type == "confirm":
                keyboard.send_keys("{ENTER}")
                logger.debug("키보드 ENTER로 %s 버튼 클릭 시도", button_type)
            else:
                keyboard.send_keys("{ESC}")
                logger.debug("키보드 ESC로 %s 버튼 클릭 시도", button_type)

            wait_for_ui_settle(TimeoutConfig.MINIMAL_DELAY)
            return True

        except Exception as e:
            logger.debug("키보드 입력 실패 (%s), 버튼 찾기로 전환: %s", button_type, e)

        # 버튼 패턴 가져오기
        button_patterns = UIConfig.DIALOG_BUTTON_PATTERNS.get(button_type, [])
        if not button_patterns:
            logger.warning("알 수 없는 버튼 유형: %s", button_type)
            return False

        # 전략 2: 버튼 찾아서 click_input() 사용 (중간 속도)
        if self._try_click_button(
            button_patterns, button_type, target_dialog, "click_input"
        ):
            return True

        # 전략 3: 최후 fallback - 기존 click() 사용 (느림, 안정성 높음)
        logger.debug("click_input() 실패, 기존 click()으로 최종 시도")
        if self._try_click_button(button_patterns, button_type, target_dialog, "click"):
            return True

        logger.warning("%s 버튼 클릭 모든 시도 실패", button_type)
        return False

    def click_cancel_button(self) -> bool:
        """
        대화상자에서 취소 버튼을 클릭합니다.

        Returns:
            bool: 취소 버튼 클릭 성공 여부
        """
        return self.click_dialog_button_unified("cancel")

    def click_confirm_button(self) -> bool:
        """
        대화상자에서 확인 버튼을 클릭합니다.

        Returns:
            bool: 확인 버튼 클릭 성공 여부
        """
        return self.click_dialog_button_unified("confirm")

    def click_flow_button(self, button_type: str, dialog: Any) -> bool:
        """Click a known flow-dialog button on the retained wrapper."""
        try:
            titles = {
                title for title, _ in UIConfig.DIALOG_BUTTON_PATTERNS[button_type]
            }
            buttons = [
                button
                for button in dialog.descendants(control_type="Button")
                if button.window_text() in titles
                and button.is_visible()
                and button.is_enabled()
            ]
            if len(buttons) != 1:
                logger.warning(
                    "Flow dialog %s button missing or ambiguous", button_type
                )
                return False
            buttons[0].click()
            return True
        except RPA_ERRORS as error:
            logger.warning("Flow dialog %s click failed: %s", button_type, error)
            return False

    def click_approval_button(self) -> bool:
        """Click the exact approval button or raise a pywinauto lookup error."""
        try:
            button = self.dlg.child_window(title="결재", control_type="Button")
            if not button.exists() or not button.is_enabled():
                raise ElementNotFoundError("결재 버튼을 찾을 수 없습니다")
            logger.info("결재 버튼 클릭")
            button.click()
            return True
        except RPA_ERRORS as error:
            logger.error("결재 버튼 클릭 실패: %s", error)
            raise
