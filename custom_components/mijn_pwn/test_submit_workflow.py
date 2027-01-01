"""Regression tests for the two-step, explicit PWN meter-reading confirmation."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from .api import PWNReadingNotPlausibleError
from .button import PWNPrepareMeterReadingButton, PWNSubmitMeterReadingButton
from .const import DATA_READING_REQUESTS, DATA_USER
from .coordinator import (
    PWNDataUpdateCoordinator,
    PWNPreparedSubmission,
    PWNReadingDraft,
    PWNSubmissionDetails,
)
from .date import PWNReadingDate
from .number import PWNReadingDraftNumber


def _coordinator() -> MagicMock:
    """Build a mocked coordinator with real preparation and confirmation behavior."""
    coordinator = MagicMock()
    coordinator.api.validate_measurement_request = AsyncMock(return_value={})
    coordinator.api.validate_plausible_reading = AsyncMock(
        return_value={"isPlausible": True, "minReading": None, "maxReading": None}
    )
    coordinator.api.submit_meter_reading = AsyncMock(
        return_value={"success": True, "errorText": ""}
    )
    coordinator._submission_lock = asyncio.Lock()
    coordinator._unloading = False
    coordinator._draft_store.async_save = AsyncMock()
    coordinator.async_save_drafts = AsyncMock()
    coordinator._draft_store.async_load = AsyncMock(return_value=None)
    coordinator._closed_reading_requests = {}
    coordinator._parse_stored_closed_request.side_effect = (
        PWNDataUpdateCoordinator._parse_stored_closed_request
    )
    coordinator._parse_stored_draft.side_effect = (
        PWNDataUpdateCoordinator._parse_stored_draft
    )
    coordinator._parse_stored_entry_time.side_effect = (
        PWNDataUpdateCoordinator._parse_stored_entry_time
    )
    coordinator._parse_stored_confirmed_reading.side_effect = (
        PWNDataUpdateCoordinator._parse_stored_confirmed_reading
    )
    coordinator._parse_stored_uncertain_submission.side_effect = (
        PWNDataUpdateCoordinator._parse_stored_uncertain_submission
    )

    def _restore_uncertain(records: object) -> None:
        """Use production per-request recovery with the synthetic coordinator."""
        PWNDataUpdateCoordinator._restore_uncertain_submissions(coordinator, records)

    coordinator._restore_uncertain_submissions.side_effect = _restore_uncertain
    coordinator._prepared_submissions = {}
    coordinator._confirmation_cancels = {}
    coordinator.confirmed_readings = {}
    coordinator.uncertain_submissions = {}
    coordinator._confirmed_store.async_save = AsyncMock()
    coordinator.last_confirmed_meter_reading = None
    coordinator.draft_readings = {
        "00012345": PWNReadingDraft(
            value=165,
            entered_at=datetime(2026, 11, 7, 9, 0, tzinfo=timezone.utc),
            reading_number="01234567890",
            reading_date=datetime(2026, 11, 7, tzinfo=timezone.utc).date(),
        )
    }
    coordinator.data = {
        DATA_USER: {"relationNumber": "0012345"},
        DATA_READING_REQUESTS: [
            {
                "openReading": True,
                "readingNumber": "01234567890",
                "amountOfWheels": 5,
                "meterNumber": "00012345",
                "readingStartDate": "2026-10-25T00:00:00.0000000Z",
                "readingDate": "2026-11-21T00:00:00.0000000Z",
                "address": {
                    "postalCode": "0000 AA",
                    "street": "Synthetic Lane",
                    "houseNumber": "1",
                    "houseNumberAddition": "",
                },
            }
        ],
    }
    coordinator.last_update_success = True

    def _details(
        meter_number: str, *, data: dict[str, object] | None = None
    ) -> PWNSubmissionDetails | None:
        """Extract a snapshot using production coordinator validation."""
        return PWNDataUpdateCoordinator.current_submission_details(
            coordinator, meter_number, data=data
        )

    def _is_prepared(details: PWNSubmissionDetails) -> bool:
        """Apply the production confirmation deadline and identity rules."""
        return PWNDataUpdateCoordinator.is_prepared_submission(coordinator, details)

    def _invalidate(meter_number: str) -> None:
        """Remove a pending confirmation from the synthetic coordinator."""
        PWNDataUpdateCoordinator.invalidate_prepared_submission(
            coordinator, meter_number
        )

    def _record(**kwargs: object) -> None:
        """Record only a confirmed final response using production behavior."""
        PWNDataUpdateCoordinator.record_confirmed_meter_submission(
            coordinator, **kwargs
        )

    async def _prepare(details: PWNSubmissionDetails) -> None:
        """Run production plausibility-check orchestration."""
        await PWNDataUpdateCoordinator.async_prepare_meter_reading(coordinator, details)

    async def _close_request(meter_number: str, reading_number: str) -> None:
        """Run the real closure transition and store the new local state."""
        await PWNDataUpdateCoordinator.async_record_closed_reading_request(
            coordinator, meter_number, reading_number
        )

    def _is_closed(meter_number: str, reading_number: str) -> bool:
        """Check a mock against the real per-meter rejection guard."""
        return PWNDataUpdateCoordinator.is_reading_request_closed(
            coordinator, meter_number, reading_number
        )

    async def _confirm(details: PWNSubmissionDetails) -> None:
        """Run production final-submission orchestration."""
        await PWNDataUpdateCoordinator.async_confirm_meter_reading(coordinator, details)

    coordinator._reading_date_in_window.side_effect = (
        PWNDataUpdateCoordinator._reading_date_in_window
    )
    coordinator.was_reading_submitted.side_effect = (
        lambda meter_number, reading_number: (
            PWNDataUpdateCoordinator.was_reading_submitted(
                coordinator, meter_number, reading_number
            )
        )
    )
    coordinator._confirmed_storage_payload.side_effect = lambda: (
        PWNDataUpdateCoordinator._confirmed_storage_payload(coordinator)
    )
    coordinator._find_open_meter_request.side_effect = (
        PWNDataUpdateCoordinator._find_open_meter_request
    )
    coordinator._valid_draft_for_request.side_effect = (
        PWNDataUpdateCoordinator._valid_draft_for_request
    )
    coordinator._extract_relation_number.side_effect = (
        PWNDataUpdateCoordinator._extract_relation_number
    )
    coordinator._normalize_meter_address.side_effect = (
        PWNDataUpdateCoordinator._normalize_meter_address
    )
    coordinator.is_submission_uncertain.side_effect = (
        lambda meter_number, reading_number: (
            PWNDataUpdateCoordinator.is_submission_uncertain(
                coordinator, meter_number, reading_number
            )
        )
    )

    async def _mark_uncertain(meter_number: str, reading_number: str) -> None:
        """Write an unresolved marker with production persistence behavior."""
        await PWNDataUpdateCoordinator._async_mark_submission_uncertain(
            coordinator, meter_number, reading_number
        )

    async def _release_uncertain(meter_number: str, reading_number: str) -> None:
        """Test the real manual release and rollback semantics."""
        await PWNDataUpdateCoordinator.async_release_uncertain_submission(
            coordinator, meter_number, reading_number
        )

    coordinator._async_mark_submission_uncertain = AsyncMock(
        side_effect=_mark_uncertain
    )
    coordinator.async_release_uncertain_submission = AsyncMock(
        side_effect=_release_uncertain
    )
    coordinator.is_reading_request_closed.side_effect = _is_closed
    coordinator.async_record_closed_reading_request = AsyncMock(
        side_effect=_close_request
    )
    coordinator.current_submission_details.side_effect = _details
    coordinator.is_prepared_submission.side_effect = _is_prepared
    coordinator.invalidate_prepared_submission.side_effect = _invalidate
    coordinator.record_confirmed_meter_submission.side_effect = _record
    coordinator.async_prepare_meter_reading = AsyncMock(side_effect=_prepare)
    coordinator.async_confirm_meter_reading = AsyncMock(side_effect=_confirm)
    return coordinator


def _buttons(
    coordinator: MagicMock,
) -> tuple[PWNPrepareMeterReadingButton, PWNSubmitMeterReadingButton]:
    """Build both actions for the same fictional water meter."""
    entry = MagicMock()
    entry.unique_id = "fictional-account"
    entry.entry_id = "fictional-entry"
    return (
        PWNPrepareMeterReadingButton(coordinator, entry, "00012345"),
        PWNSubmitMeterReadingButton(coordinator, entry, "00012345"),
    )


class TestSubmissionWorkflow(unittest.IsolatedAsyncioTestCase):
    """Ensure each water meter reading requires a fresh explicit confirmation."""

    async def test_first_button_checks_only_second_button_submits(self) -> None:
        """Never submit a reading as a side effect of its plausibility check."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        self.assertTrue(check_button.available)
        self.assertFalse(confirm_button.available)
        coordinator.api.submit_meter_reading.assert_not_awaited()

        await check_button.async_press()

        coordinator.api.validate_measurement_request.assert_awaited_once_with(
            "01234567890", coordinator.data[DATA_READING_REQUESTS][0]["address"]
        )
        coordinator.api.validate_plausible_reading.assert_awaited_once()
        coordinator.api.submit_meter_reading.assert_not_awaited()
        self.assertTrue(confirm_button.available)
        self.assertIsNone(coordinator.last_confirmed_meter_reading)

        await confirm_button.async_press()

        coordinator.api.submit_meter_reading.assert_awaited_once()
        self.assertEqual(coordinator.last_confirmed_meter_reading.value, 165)
        self.assertEqual(
            coordinator.last_confirmed_meter_reading.reading_number,
            "01234567890",
        )
        self.assertFalse(confirm_button.available)
        self.assertFalse(check_button.available)
        self.assertEqual(coordinator._prepared_submissions, {})

    async def test_short_relation_numbers_and_optional_addition(self) -> None:
        """Enable checking for every supported customer number length and no addition."""
        for length in range(1, 8):
            for addition in (
                {},
                {"houseNumberAddition": None},
                {"houseNumberAddition": ""},
            ):
                with self.subTest(length=length, addition=addition):
                    coordinator = _coordinator()
                    relation = "1" * length
                    coordinator.data[DATA_USER]["relationNumber"] = relation
                    coordinator.api.validate_measurement_request.return_value = {
                        "relationNumber": relation.zfill(10),
                    }
                    address = coordinator.data[DATA_READING_REQUESTS][0]["address"]
                    address.pop("houseNumberAddition")
                    address.update(addition)
                    check, confirm = _buttons(coordinator)
                    self.assertTrue(check.available)
                    self.assertFalse(confirm.available)
                    await check.async_press()
                    self.assertTrue(confirm.available)
                    normalized_address = {**address, "houseNumberAddition": ""}
                    coordinator.api.validate_measurement_request.assert_awaited_once_with(
                        "01234567890", normalized_address
                    )
                    coordinator.api.validate_plausible_reading.assert_awaited_once_with(
                        "01234567890",
                        relation.zfill(7),
                        165,
                        datetime(2026, 11, 7, tzinfo=timezone.utc).date(),
                        normalized_address,
                        5,
                    )
                    coordinator.api.submit_meter_reading.assert_not_awaited()
                    self.assertEqual(
                        [item[0] for item in coordinator.api.mock_calls],
                        ["validate_measurement_request", "validate_plausible_reading"],
                    )

    async def test_short_relation_without_provider_corroboration_blocks_plausibility(
        self,
    ) -> None:
        """Never use a guessed relation identifier when request validation is ambiguous."""
        for response in (
            {},
            {"relationNumber": None},
            {"relationNumber": "0000099999"},
            {"relationNumber": "0012345"},
        ):
            with self.subTest(
                response_type=type(response.get("relationNumber")).__name__
            ):
                coordinator = _coordinator()
                coordinator.data[DATA_USER]["relationNumber"] = "12345"
                coordinator.api.validate_measurement_request.return_value = response
                check, confirm = _buttons(coordinator)
                self.assertTrue(check.available)
                with self.assertRaisesRegex(
                    HomeAssistantError, "could not verify the relation number"
                ):
                    await check.async_press()
                coordinator.api.validate_measurement_request.assert_awaited_once()
                coordinator.api.validate_plausible_reading.assert_not_awaited()
                coordinator.api.submit_meter_reading.assert_not_awaited()
                self.assertFalse(confirm.available)

    async def test_short_relation_recheck_revokes_prior_approval(self) -> None:
        """An uncorroborated recheck cannot reuse an earlier successful check."""
        coordinator = _coordinator()
        coordinator.data[DATA_USER]["relationNumber"] = "12345"
        coordinator.api.validate_measurement_request.return_value = {
            "relationNumber": "0000012345",
        }
        check, confirm = _buttons(coordinator)
        await check.async_press()
        self.assertTrue(confirm.available)
        coordinator.api.validate_measurement_request.return_value = {
            "relationNumber": "0000099999",
        }
        with self.assertRaisesRegex(HomeAssistantError, "could not verify"):
            await check.async_press()
        self.assertFalse(confirm.available)
        coordinator.api.validate_plausible_reading.assert_awaited_once()
        with self.assertRaises(HomeAssistantError):
            await confirm.async_press()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_invalid_relation_or_required_address_blocks_check(self) -> None:
        """Reject malformed identities and missing required address metadata."""
        for relation in (
            None,
            "",
            "12345678",
            "0123456789",
            "１２３",
            True,
            "1/2",
            " 123",
            12345,
        ):
            with self.subTest(relation_type=type(relation).__name__):
                coordinator = _coordinator()
                coordinator.data[DATA_USER]["relationNumber"] = relation
                check, confirm = _buttons(coordinator)
                self.assertFalse(check.available)
                self.assertFalse(confirm.available)
                coordinator.api.validate_measurement_request.assert_not_awaited()
        for key in ("postalCode", "street", "houseNumber"):
            with self.subTest(key=key):
                coordinator = _coordinator()
                coordinator.data[DATA_READING_REQUESTS][0]["address"].pop(key)
                check, confirm = _buttons(coordinator)
                self.assertFalse(check.available)
                self.assertFalse(confirm.available)

    async def test_input_enables_check_without_poll_or_submission(self) -> None:
        """Use the real number/date input actions before the check becomes available."""
        coordinator = _coordinator()
        coordinator.draft_readings.clear()
        coordinator.data[DATA_USER]["relationNumber"] = "12345"
        coordinator.data[DATA_READING_REQUESTS][0]["address"].pop("houseNumberAddition")
        entry = MagicMock()
        entry.unique_id = "fictional-account"
        entry.entry_id = "fictional-entry"
        number = PWNReadingDraftNumber(coordinator, entry, "00012345")
        observation = PWNReadingDate(coordinator, entry, "00012345")
        check, confirm = _buttons(coordinator)
        self.assertFalse(check.available)
        self.assertFalse(observation.available)
        with patch.object(number, "async_write_ha_state"):
            await number.async_set_native_value(165)
        self.assertTrue(observation.available)
        self.assertFalse(check.available)
        await observation.async_set_value(date(2026, 10, 25))
        self.assertTrue(check.available)
        self.assertFalse(confirm.available)
        coordinator.async_update_listeners.assert_called()
        coordinator.api.validate_measurement_request.assert_not_awaited()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    def test_exact_relation_formats(self) -> None:
        """Preserve the established padded and prefixed identifiers."""
        for relation, expected in (("0012345", "0012345"), ("0000012345", "0012345")):
            with self.subTest(length=len(relation)):
                coordinator = _coordinator()
                coordinator.data[DATA_USER]["relationNumber"] = relation
                details = coordinator.current_submission_details("00012345")
                self.assertEqual(details.relation_number, expected)

    def test_date_window_in_utc_and_negative_offset(self) -> None:
        """Enforce inclusive local-calendar bounds regardless of runner timezone."""
        cases = (
            ("UTC", date(2026, 10, 25), date(2026, 11, 21)),
            ("America/Los_Angeles", date(2026, 10, 24), date(2026, 11, 20)),
        )
        for zone, start, end in cases:
            with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", ZoneInfo(zone)):
                for observation, available in (
                    (start - timedelta(days=1), False),
                    (start, True),
                    (end, True),
                    (end + timedelta(days=1), False),
                ):
                    with self.subTest(zone=zone, observation=observation):
                        coordinator = _coordinator()
                        coordinator.draft_readings["00012345"] = PWNReadingDraft(
                            165,
                            datetime(2026, 11, 7, tzinfo=timezone.utc),
                            "01234567890",
                            observation,
                        )
                        check, _ = _buttons(coordinator)
                        self.assertEqual(check.available, available)

    def test_future_observation_date_without_end_bound(self) -> None:
        """Reject a future local date even when the provider omits the upper bound."""
        coordinator = _coordinator()
        coordinator.data[DATA_READING_REQUESTS][0]["readingDate"] = None
        now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        coordinator.draft_readings["00012345"] = PWNReadingDraft(
            165,
            now,
            "01234567890",
            now.date() + timedelta(days=1),
        )
        with (
            patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", timezone.utc),
            patch("homeassistant.util.dt.now", return_value=now),
        ):
            check, _ = _buttons(coordinator)
            self.assertFalse(check.available)

    async def test_nonempty_and_malformed_additions(self) -> None:
        """Keep real additions intact and reject non-text or overlong additions."""
        coordinator = _coordinator()
        address = coordinator.data[DATA_READING_REQUESTS][0]["address"]
        address["houseNumberAddition"] = "A-2"
        check, confirm = _buttons(coordinator)
        self.assertTrue(check.available)
        await check.async_press()
        self.assertTrue(confirm.available)
        coordinator.api.validate_measurement_request.assert_awaited_once_with(
            "01234567890", address
        )
        address["houseNumberAddition"] = "B"
        self.assertFalse(confirm.available)
        for malformed in (False, 1, [], "X" * 256):
            with self.subTest(value_type=type(malformed).__name__):
                address["houseNumberAddition"] = malformed
                self.assertFalse(check.available)
                self.assertFalse(confirm.available)
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_changed_account_during_request_validation_never_checks_or_arms(
        self,
    ) -> None:
        """Reject a new account identity before the account-bound plausibility read."""
        coordinator = _coordinator()
        coordinator.data[DATA_USER]["relationNumber"] = "12345"
        check, confirm = _buttons(coordinator)

        async def change_account(*args: object) -> dict[str, object]:
            """Simulate a different relation identity before PWN validation returns."""
            coordinator.data[DATA_USER]["relationNumber"] = "54321"
            return {}

        coordinator.api.validate_measurement_request.side_effect = change_account
        with self.assertRaisesRegex(HomeAssistantError, "could not approve"):
            await check.async_press()
        self.assertFalse(confirm.available)
        coordinator.api.validate_plausible_reading.assert_not_awaited()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_confirmation_without_prior_check_is_rejected(self) -> None:
        """A single press of the old submission button cannot submit directly."""
        coordinator = _coordinator()
        _, confirm_button = _buttons(coordinator)

        with self.assertRaisesRegex(HomeAssistantError, "First check"):
            await confirm_button.async_press()

        coordinator.api.validate_plausible_reading.assert_not_awaited()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_expired_confirmation_requires_new_check(self) -> None:
        """Do not submit the old draft after the two-minute window expires."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        approved = coordinator._prepared_submissions["00012345"]
        coordinator._prepared_submissions["00012345"] = PWNPreparedSubmission(
            details=approved.details,
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )

        self.assertFalse(confirm_button.available)
        with self.assertRaisesRegex(HomeAssistantError, "within two minutes"):
            await confirm_button.async_press()
        coordinator.api.submit_meter_reading.assert_not_awaited()

        await check_button.async_press()
        self.assertTrue(confirm_button.available)

    async def test_modified_draft_revokes_confirmation(self) -> None:
        """An edited value or entry timestamp must invalidate previous approval."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        old_draft = coordinator.draft_readings["00012345"]
        coordinator.draft_readings["00012345"] = PWNReadingDraft(
            value=166,
            entered_at=old_draft.entered_at + timedelta(seconds=1),
            reading_number=old_draft.reading_number,
            reading_date=old_draft.reading_date,
        )
        self.assertFalse(confirm_button.available)
        with self.assertRaises(HomeAssistantError):
            await confirm_button.async_press()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_changed_request_or_address_invalidates_confirmation(self) -> None:
        """A new opname number or changed connection address requires reapproval."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        coordinator.data[DATA_READING_REQUESTS][0]["address"]["houseNumber"] = "2"

        self.assertFalse(confirm_button.available)
        with self.assertRaises(HomeAssistantError):
            await confirm_button.async_press()
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_false_plausibility_cannot_arm_confirmation(self) -> None:
        """Do not reveal a confirmation action when PWN rejects the reading."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        coordinator.api.validate_plausible_reading.side_effect = (
            PWNReadingNotPlausibleError(160, 170)
        )
        with self.assertRaisesRegex(HomeAssistantError, "implausible"):
            await check_button.async_press()
        self.assertFalse(confirm_button.available)
        self.assertEqual(coordinator._prepared_submissions, {})
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_request_change_during_check_never_arms_confirmation(self) -> None:
        """Discard approval if the draft changes while awaiting the PWN API."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)

        async def _modify_during_check(*args: object) -> dict[str, object]:
            """Simulate editing the draft during the remote plausibility call."""
            old_draft = coordinator.draft_readings["00012345"]
            coordinator.draft_readings["00012345"] = PWNReadingDraft(
                value=170,
                entered_at=old_draft.entered_at,
                reading_number=old_draft.reading_number,
            )
            return {"isPlausible": True, "minReading": None, "maxReading": None}

        coordinator.api.validate_plausible_reading.side_effect = _modify_during_check
        with self.assertRaisesRegex(HomeAssistantError, "could not approve"):
            await check_button.async_press()
        self.assertFalse(confirm_button.available)
        coordinator.api.submit_meter_reading.assert_not_awaited()

    async def test_final_post_failure_preserves_confirmed_and_disarms(self) -> None:
        """Do not update previously confirmed sensors on a failed final POST."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        coordinator.api.submit_meter_reading.side_effect = UpdateFailed(
            "fictional-private-upstream-error"
        )

        with self.assertRaisesRegex(HomeAssistantError, "not confirmed"):
            await confirm_button.async_press()

        self.assertIsNone(coordinator.last_confirmed_meter_reading)
        self.assertEqual(coordinator._prepared_submissions, {})
        self.assertFalse(check_button.available)
        self.assertFalse(confirm_button.available)
        self.assertTrue(coordinator.is_submission_uncertain("00012345", "01234567890"))
        coordinator._confirmed_store.async_save.assert_awaited_once()
        self.assertEqual(
            coordinator._confirmed_store.async_save.await_args.args[0][
                "unresolved_submissions"
            ][0]["reading_number"],
            "01234567890",
        )

    async def test_second_confirm_press_cannot_repeat_final_post(self) -> None:
        """A completed confirmation cannot be reused even after an API timeout."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        await confirm_button.async_press()

        with self.assertRaises(HomeAssistantError):
            await confirm_button.async_press()
        self.assertEqual(coordinator.api.submit_meter_reading.await_count, 1)

    async def test_check_and_confirm_ids_remain_distinct(self) -> None:
        """Keep a stable existing confirmation ID and add a separate check ID."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        self.assertEqual(
            check_button.unique_id,
            "fictional-account_reading_meter_00012345_prepare_meter_reading",
        )
        self.assertEqual(
            confirm_button.unique_id,
            "fictional-account_reading_meter_00012345_submit_meter_reading",
        )

    async def test_new_draft_requires_another_confirmation(self) -> None:
        """Clearing a previous approval must block a new edited value."""
        coordinator = _coordinator()
        check_button, confirm_button = _buttons(coordinator)
        await check_button.async_press()
        coordinator.invalidate_prepared_submission("00012345")
        self.assertFalse(confirm_button.available)
        coordinator.api.submit_meter_reading.assert_not_awaited()
