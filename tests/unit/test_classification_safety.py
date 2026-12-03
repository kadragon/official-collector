# Trace: backlog.md - Task-card selection and confirmation fast pass
"""Regressions for document identity, reception evidence and failed learning."""

from unittest.mock import MagicMock, Mock

import pytest
import main
from dialogs.dialog_classifier import DialogAction
from services.dialog_handler import DialogHandler
from services.document_processor import DocumentProcessor
from services.official_service import OfficialCollector


def test_final_consent_cannot_approve_a_changed_document(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.document_processor = Mock()
    app.document_processor.get_pending_updates_count.return_value = (0, 0)
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.get_official_title.side_effect = ["old", "NEW"]
    app._classify_document = Mock(return_value=3)
    app._process_approval_document = Mock(return_value=False)
    monkeypatch.setattr(main, "clear_screen", lambda: None)
    app.run()
    app._process_approval_document.assert_not_called()


@pytest.mark.parametrize("changed_during_match", [False, True])
def test_final_matching_keeps_original_document_identity(changed_during_match):
    app = main.Main.__new__(main.Main)
    app.collector = Mock()
    app.collector.get_official_title.side_effect = (
        ["old", "NEW"] if changed_during_match else ["NEW"]
    )
    app.task_card_handler = Mock()
    app.document_processor = Mock()
    app.document_processor.process_task_card_matching.side_effect = (
        lambda title, manual_selection: manual_selection("Suggested")
    )
    assert not app._process_approval_document("old", "old")
    app.task_card_handler.capture.assert_not_called()
    app.collector.approve_reviewed_document.assert_not_called()


@pytest.mark.parametrize("waits", [[False], [True, False]])
def test_reception_without_success_evidence_discards_learning(waits):
    collector = OfficialCollector.__new__(OfficialCollector)
    collector.dlg = MagicMock()
    collector.dialog_handler = DialogHandler(collector.dlg, Mock())
    collector._wait_for_condition = Mock(side_effect=waits)
    collector.button_controller = Mock()
    collector.apply_approval_names = Mock(return_value=True)
    app = main.Main.__new__(main.Main)
    app.collector = collector
    app.document_processor = Mock()
    app.document_processor.process_reception_document.return_value = ("Kim", None)
    assert not app._handle_reception_document("budget")
    app.document_processor.discard_reception_update.assert_called_once_with("budget")


@pytest.mark.parametrize("action", [DialogAction.UNKNOWN, DialogAction.APPROVE])
def test_unknown_reception_result_is_never_confirmed(action):
    handler = DialogHandler(Mock(), Mock())
    handler.dlg.wrapper_object.return_value.descendants.return_value = [
        handler.dlg.child_window.return_value
    ]
    handler.get_quick_dialog_text = Mock(return_value="unverified")
    handler.dialog_classifier.classify_dialog_action.return_value = action
    assert (
        handler.handle_reception_result(lambda predicate, **kwargs: predicate())
        is False
    )
    handler.dlg.child_window.return_value.child_window.return_value.click.assert_not_called()


@pytest.mark.parametrize("action", [DialogAction.CONTINUE, DialogAction.EXIT])
def test_reception_success_leaves_known_prompt_for_main_loop(action):
    collector = OfficialCollector.__new__(OfficialCollector)
    collector.dlg = MagicMock()
    collector.dialog_handler = DialogHandler(collector.dlg, Mock())
    collector.dialog_handler.get_quick_dialog_text = Mock(
        side_effect=[
            "문서를 접수하시겠습니까?",
            (
                "다음 문서를 처리하겠습니까?"
                if action == DialogAction.CONTINUE
                else "종료하시겠습니까?"
            ),
        ]
    )
    window = collector.dlg.child_window.return_value
    collector.dlg.wrapper_object.return_value.descendants.return_value = [window]
    window.descendants.return_value = [window.child_window.return_value]
    collector.dialog_handler.dialog_classifier.classify_dialog_action.return_value = (
        action
    )
    collector._wait_for_condition = Mock(
        side_effect=lambda predicate, **kwargs: predicate()
    )
    assert collector.reception(None) is True
    # Reception confirmation is clicked once; next/exit stays for load verification.
    assert (
        collector.dlg.child_window.return_value.child_window.return_value.click.call_count
        == 1
    )


def test_missing_circulation_acknowledgment_stops_before_result():
    collector = OfficialCollector.__new__(OfficialCollector)
    collector.dlg = MagicMock()
    collector.dialog_handler = Mock()
    collector.dialog_handler.handle_reception_confirmation.return_value = True
    collector.dialog_handler.handle_circulation_completion.return_value = False
    collector._wait_for_condition = Mock()
    assert collector.reception("Shared") is False
    collector.dialog_handler.handle_reception_result.assert_not_called()


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("failure", [False, RuntimeError("offline")])
def test_failed_learning_retains_latest_mapping_for_retry(embedded, failure):
    store = Mock()
    processor = DocumentProcessor(store, [], [], [])
    embedding = [1.0] if embedded else None
    processor._queue_reception_update("retry", "Old", "none", embedding)
    processor._queue_reception_update("retry", "Latest", "none", embedding)
    processor._queue_card_update("retry", "Latest", embedding)
    processor._queue_card_update("saved", "Saved", embedding)
    reception = getattr(
        store,
        "upsert_reception_with_embedding" if embedded else "upsert_reception_embedding",
    )
    card = getattr(
        store, "upsert_card_with_embedding" if embedded else "upsert_card_embedding"
    )
    reception.side_effect = [failure, True]
    card.side_effect = [failure, True, True]
    processor.flush_pending_updates()
    assert processor.get_pending_updates_count() == (1, 1)
    assert processor.pending_reception_updates[0]["approval"] == "Latest"
    assert processor.pending_card_updates[0]["title"] == "retry"
    processor.flush_pending_updates()
    assert processor.get_pending_updates_count() == (0, 0)


@pytest.mark.parametrize("remaining", [(0, 0), (1, 0), (0, 1)])
def test_flush_reports_success_only_when_no_failed_mappings_remain(
    monkeypatch, remaining
):
    app = main.Main.__new__(main.Main)
    app.document_processor = Mock()
    app.document_processor.get_pending_updates_count.side_effect = [
        (1, 1),
        remaining,
        remaining,
    ]
    success = Mock()
    warning = Mock()
    monkeypatch.setattr(main, "print_success", success)
    monkeypatch.setattr(main, "print_warning", warning)
    app._flush_all_pending_updates()
    assert app.document_processor.flush_pending_updates.call_count == (
        2 if any(remaining) else 1
    )
    assert success.call_count == (0 if any(remaining) else 1)
    assert warning.call_count == (1 if any(remaining) else 0)


@pytest.mark.parametrize(
    "previous", ["문서를 접수하시겠습니까?", "공람지정을 완료하였습니다."]
)
def test_reception_waits_past_previous_dialog_for_verified_result(previous):
    from config import TimeoutConfig
    from dialogs.dialog_classifier import DialogClassifier

    handler = DialogHandler(Mock(), DialogClassifier())
    handler.dlg.wrapper_object.return_value.descendants.return_value = [
        handler.dlg.child_window.return_value
    ]
    handler.dlg.child_window.return_value.exists.return_value = True
    handler.get_quick_dialog_text = Mock(
        side_effect=[previous, "다음 문서를 처리하겠습니까?"]
    )
    polls = []

    def wait(predicate, timeout, **kwargs):
        assert timeout == TimeoutConfig.REVIEW_RESULT_WAIT
        polls.append(predicate())
        polls.append(predicate())
        return polls[-1]

    assert handler.handle_reception_result(wait)
    assert polls == [False, True]
    handler.dlg.child_window.return_value.child_window.return_value.click.assert_not_called()


def test_reception_result_uses_detailed_text_when_body_is_unreadable():
    from dialogs.dialog_classifier import DialogClassifier

    handler = DialogHandler(Mock(), DialogClassifier())
    handler.dlg.wrapper_object.return_value.descendants.return_value = [
        handler.dlg.child_window.return_value
    ]
    handler.dlg.child_window.return_value.exists.return_value = True
    handler.get_quick_dialog_text = Mock(return_value="확인")
    handler.get_detailed_dialog_text = Mock(return_value="종료하시겠습니까?")
    assert handler.handle_reception_result(lambda predicate, **kwargs: predicate())
    handler.get_detailed_dialog_text.assert_called_once_with(
        handler.dlg.child_window.return_value
    )


def test_reception_circulation_completion_is_not_a_final_result():
    from dialogs.dialog_classifier import DialogClassifier

    handler = DialogHandler(Mock(), DialogClassifier())
    handler.dlg.wrapper_object.return_value.descendants.return_value = [
        handler.dlg.child_window.return_value
    ]
    handler.dlg.child_window.return_value.exists.return_value = True
    handler.get_quick_dialog_text = Mock(return_value="공람지정을 완료하였습니다.")
    assert not handler.handle_reception_result(lambda predicate, **kwargs: predicate())


def test_final_flush_retries_only_retained_mappings(monkeypatch):
    store = Mock()
    store.upsert_reception_embedding.side_effect = [False, True]
    processor = DocumentProcessor(store, [], [], [])
    processor._queue_reception_update("retry", "Handler", None)
    processor._queue_card_update("saved", "Card")
    app = main.Main.__new__(main.Main)
    app.document_processor = processor
    monkeypatch.setattr(main, "print_info", Mock())

    app._flush_all_pending_updates()

    assert processor.get_pending_updates_count() == (0, 0)
    assert store.upsert_reception_embedding.call_count == 2
    store.upsert_card_embedding.assert_called_once_with("saved", "Card")


def test_unknown_stage_stops_without_task_card_processing(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.handle_document_flow_dialog.return_value = True
    app.collector.get_official_title.return_value = "전자결재: unknown stage"
    app.document_processor = Mock()
    app.document_processor.get_pending_updates_count.return_value = (0, 0)
    app._classify_document = Mock(side_effect=[5, None])
    monkeypatch.setattr(main, "clear_screen", Mock())
    monkeypatch.setattr(main, "wait_for_document_turnaround", Mock())

    app.run()

    app.document_processor.process_task_card_matching.assert_not_called()
    app._classify_document.assert_called_once()


def test_main_handles_exit_followup_before_reading_document(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.handle_document_flow_dialog.side_effect = [
        main.DocumentFlowState.EXIT,
        False,
    ]
    app.document_processor = Mock()
    app.document_processor.get_pending_updates_count.return_value = (0, 0)
    monkeypatch.setattr(main, "clear_screen", Mock())
    summary = Mock()
    monkeypatch.setattr(main, "print_final_result", summary)

    app.run()

    app.collector.get_official_title.assert_not_called()
    app.collector.handle_document_flow_dialog.assert_called_with(
        main.DocumentFlowState.EXIT
    )
    summary.assert_called_once_with(0, 0)


@pytest.mark.parametrize("answer", [None, "", "   "])
def test_interactive_continuation_without_answer_leaves_dialog_untouched(
    monkeypatch, answer
):
    app = main.Main.__new__(main.Main)
    app.auto_continue = False
    app.collector = Mock()
    monkeypatch.setattr(main, "get_timed_text_input", lambda *args, **kwargs: answer)

    assert app._handle_flow_state(main.DocumentFlowState.CONTINUE) is False
    assert app.collector.mock_calls == []


def test_run_attempts_pending_learning_even_if_flow_read_raises(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.side_effect = ValueError(
        "window unavailable"
    )
    app._flush_all_pending_updates = Mock()
    monkeypatch.setattr(main, "clear_screen", Mock())

    with pytest.raises(ValueError, match="window unavailable"):
        app.run()

    app._flush_all_pending_updates.assert_called_once_with()


def test_automatic_mode_requests_consent_to_a_second_continuation(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.handle_document_flow_dialog.return_value = main.FollowupContinuation(
        Mock()
    )
    app._flush_all_pending_updates = Mock()
    monkeypatch.setattr(main, "clear_screen", Mock())
    read = Mock(return_value=None)
    monkeypatch.setattr(main, "get_timed_text_input", read)

    app.run()

    read.assert_called_once()
    app.collector.handle_document_flow_dialog.assert_called_once()
    app.collector.get_official_title.assert_not_called()


def test_interrupted_final_approval_does_not_flush_unverified_learning(monkeypatch):
    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.handle_document_flow_dialog.return_value = True
    app.collector.get_official_title.return_value = "전자결재: pending"
    app.collector.approve_reviewed_document.side_effect = KeyboardInterrupt
    app._classify_document = Mock(return_value=3)
    app.task_card_handler = Mock()
    app.task_card_handler.capture.return_value = "New Card"
    store = Mock()
    store.retrieve_card_by_title.return_value = "Suggested Card"
    app.document_processor = DocumentProcessor(store, [], [], [])
    monkeypatch.setattr(main, "clear_screen", Mock())

    with pytest.raises(KeyboardInterrupt):
        app.run()

    store.upsert_card_embedding.assert_not_called()


@pytest.mark.parametrize("failed_read", ["title", "roles", "title_recheck"])
def test_next_document_read_failure_flushes_prior_verified_mappings(
    monkeypatch, failed_read
):
    from pywinauto.findwindows import ElementNotFoundError

    app = main.Main.__new__(main.Main)
    app.auto_continue = True
    app.collector = Mock()
    app.collector.check_document_flow_state.return_value = (
        main.DocumentFlowState.CONTINUE
    )
    app.collector.handle_document_flow_dialog.return_value = True
    app.task_card_handler = Mock()
    app.task_card_handler.capture.return_value = "Verified Card"
    backend = Mock()
    backend.retrieve_card_by_title.return_value = "Suggested Card"
    backend.upsert_card_embedding.return_value = True
    app.document_processor = DocumentProcessor(backend, [], [], [])
    monkeypatch.setattr(main, "wait_for_document_turnaround", Mock())
    monkeypatch.setattr(main, "clear_screen", Mock())

    next_title_reads = 0

    def read_title():
        nonlocal next_title_reads
        if not app.collector.approve_reviewed_document.called:
            return "전자결재: [a] [b] previous"
        next_title_reads += 1
        if failed_read == "title" or (
            failed_read == "title_recheck" and next_title_reads == 2
        ):
            raise ElementNotFoundError()
        return "전자결재: [a] [b] next"

    def classify_document(_title):
        if failed_read == "roles" and app.collector.approve_reviewed_document.called:
            raise ElementNotFoundError()
        return 3

    app._classify_document = classify_document
    app.collector.get_official_title.side_effect = read_title
    app.collector.approve_reviewed_document.return_value = True

    with pytest.raises(ElementNotFoundError):
        app.run()

    app.collector.approve_reviewed_document.assert_called_once()
    backend.upsert_card_embedding.assert_called_once_with("previous", "Verified Card")
    assert app.document_processor.get_pending_updates_count() == (0, 0)
