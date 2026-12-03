# Trace: #135, #136, #139, #145
"""Win32 organization-tree lookup and approver identity resolution."""

from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from config import TimeoutConfig, UIConfig
from utils.error_handler import handle_pywinauto_error, setup_logger
from utils.performance_logger import log_execution_time
from utils.rpa_errors import RPA_ERRORS

logger = setup_logger(__name__)


@dataclass(frozen=True)
class Approver:
    """One approval-line member.

    Attributes:
        department: Org-chart department node, e.g. "정보전산원".
        name: Person name, matched against the first token of the tree
            node text, e.g. "김승현" matches "김승현 정보전산원장".
    """

    department: str
    name: str


def match_node_text(node_texts: List[str], name: str) -> str:
    """Return the tree node text whose first token equals name.

    Raises:
        ValueError: No match, or more than one match (homonym).
    """
    hits = [text for text in node_texts if text.split() and text.split()[0] == name]
    if not hits:
        raise ValueError(f"조직도에서 찾을 수 없음: {name}")
    if len(hits) > 1:
        raise ValueError(f"조직도 동명이인: {name} ({hits})")
    return hits[0]


class ApprovalOrgChart:
    """Read departments and members from the approval editor."""

    def __init__(self, timeout: float = TimeoutConfig.APPROVAL_LINE_WAIT) -> None:
        """Initialize the handler.

        Args:
            timeout: Per-step bound for add/reorder verification waits.
        """
        self.timeout = timeout

    def _child_texts(self, node: Any) -> List[str]:
        """Return child node texts; empty on error or while lazy-loading."""
        try:
            return [child.text() for child in node.children()]
        except RPA_ERRORS as exc:
            logger.debug("하위 노드 조회 실패: %s", exc)
            return []

    @log_execution_time(logger)
    @handle_pywinauto_error("Org-chart departments", logger, default_return=[])
    def list_departments(
        self, dialog: Any, wait_for_condition: Callable[..., bool]
    ) -> List[str]:
        """List exact department nodes under the verified organization root."""
        tree = self._find_visible_tree(dialog)
        if tree is None:
            return []
        root = tree.get_item([UIConfig.ORGCHART_ROOT_NODE], exact=True)
        root.expand()
        if not wait_for_condition(
            lambda: self._child_texts(root), timeout=self.timeout
        ):
            logger.warning("Org-chart departments unavailable")
            return []
        return self._child_texts(root)

    @log_execution_time(logger)
    @handle_pywinauto_error("Org-chart members", logger, default_return=[])
    def list_department_members(
        self, dialog: Any, department: str, wait_for_condition: Callable[..., bool]
    ) -> List[str]:
        """Expose member lists to the selection UI."""
        return (
            self._read_department_members(dialog, department, wait_for_condition) or []
        )

    @handle_pywinauto_error("Org-chart department read", logger, default_return=None)
    def _read_department_members(
        self, dialog: Any, department: str, wait_for_condition: Callable[..., bool]
    ) -> Optional[List[str]]:
        """Return an empty list for a verified leaf and None on incomplete reads."""
        tree = self._find_visible_tree(dialog)
        if tree is None or not department:
            return None
        node = tree.get_item([UIConfig.ORGCHART_ROOT_NODE, department], exact=True)
        if node.text() != department:
            logger.error("Org-chart department mismatch: %s", department)
            return None
        if node.item().cChildren == 0:
            return []
        node.expand()
        members: List[str] = []

        def members_ready() -> bool:
            members[:] = self._child_texts(node)
            return bool(members)

        if not wait_for_condition(members_ready, timeout=self.timeout):
            logger.warning("Org-chart members unavailable: %s", department)
            return None
        return members

    @log_execution_time(logger)
    def resolve_approvers(
        self, dialog: Any, names: List[str], wait_for_condition: Callable[..., bool]
    ) -> Optional[List[Approver]]:
        """Resolve stored names to unique departments; refuse homonyms."""
        if not names or len(set(names)) != len(names):
            logger.warning("Approval line has empty or duplicate names: %s", names)
            return None
        matches = self._scan_org_members(dialog, names, wait_for_condition)
        if matches is None or any(
            len(candidates) != 1 for candidates in matches.values()
        ):
            logger.warning("Approval line cannot resolve names uniquely: %s", names)
            return None
        return [matches[name][0] for name in names]

    def _scan_org_members(
        self, dialog: Any, names: List[str], wait_for_condition: Callable[..., bool]
    ) -> Optional[dict[str, List[Approver]]]:
        departments = self.list_departments(dialog, wait_for_condition)
        if not departments:
            return None
        matches: dict[str, List[Approver]] = {name: [] for name in names}
        for department in departments:
            members = self._read_department_members(
                dialog, department, wait_for_condition
            )
            if members is None:
                logger.warning("Approval line resolution incomplete: %s", department)
                return None
            for text in members:
                tokens = text.split()
                if tokens and tokens[0] in matches:
                    matches[tokens[0]].append(Approver(department, tokens[0]))
        return matches

    def _resolve_person_node(
        self,
        tree: Any,
        approver: Approver,
        wait_for_condition: Callable[..., bool],
    ) -> Optional[str]:
        """Expand the department and resolve the person's node text."""
        try:
            department = tree.get_item(
                [UIConfig.ORGCHART_ROOT_NODE, approver.department], exact=True
            )
            if department.text() != approver.department:
                logger.error("부서 노드 불일치: %s", approver.department)
                return None
            department.expand()
        except RPA_ERRORS as exc:
            logger.error("부서 노드 미발견: %s (%s)", approver.department, exc)
            return None
        if not wait_for_condition(
            lambda: self._child_texts(department), timeout=self.timeout
        ):
            logger.error("부서 하위 목록 미로딩: %s", approver.department)
            return None
        try:
            return match_node_text(self._child_texts(department), approver.name)
        except ValueError as exc:
            logger.error("직원 매칭 실패: %s", exc)
            return None

    def _find_visible_tree(self, dialog: Any, quiet: bool = False) -> Optional[Any]:
        """Return the visible org-chart TreeView, if any."""
        try:
            trees = dialog.descendants(class_name="SysTreeView32")
        except RPA_ERRORS as exc:
            if not quiet:
                logger.error("트리 조회 실패: %s", exc)
            return None
        for tree in trees:
            try:
                if tree.is_visible():
                    return tree
            except RPA_ERRORS as exc:
                logger.debug("트리 가시성 확인 실패: %s", exc)
        return None
