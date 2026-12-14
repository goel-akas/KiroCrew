import type { ReactNode } from 'react'

import { NextRunIn } from '../components/NextRunIn'
import { isAutoPaused } from '../appRunState'
import { fmtDateTimeNumeric, fmtRelative, fmtTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { CronJob } from '../types'
import { isCancelledByUser } from '../utils/cronCancelled'
import { isPartlyBlocked } from '../utils/cronPartlyBlocked'
import { runWaitingUntil } from '../utils/cronRunWait'

/** A past time as the row words it: "just now", else the locale's own
 *  relative form in the largest unit that fits ("9h ago", "1y ago"), which
 *  matches how the next run reads. */
function fmtAgo(ts: number): string {
  if (Math.floor(Date.now() / 1000 - ts) < 60) return i18nT('pages.schedulePage.just_now')
  return fmtRelative(ts * 1000, { numeric: 'always' })
}

/** Why the next run sits later than the schedule says: a job with auto-pause
 *  off (or a raised limit) that keeps failing backs off, and `next_run_ts`
 *  already carries the shift. The gateway sends `failure_backoff_until` only
 *  when the backoff moved the next run; a past value has elapsed and explains
 *  nothing. */
function backoffNote(j: CronJob): string {
  return typeof j.failure_backoff_until === 'number' && j.failure_backoff_until > Date.now() / 1000
    ? i18nT('pages.schedulePage.backing_off_after_n_failures', {
      count: j.consecutive_failures ?? 0,
      time: fmtTime(j.failure_backoff_until),
    })
    : ''
}

/** The hover text of the When cell: the next run's full date, and the backoff
 *  that moved it. */
export function jobWhenTitle(j: CronJob): string {
  const next = j.next_run_ts ? fmtDateTimeNumeric(j.next_run_ts) : ''
  const note = backoffNote(j)
  return note ? `${next}\n${note}\n${i18nT('pages.schedulePage.backoff_ends_on_success')}` : next
}

/**
 * The When cell: when the job runs next and how its last run went, which is
 * also the job's status, so the list needs no Status column.
 *
 * Line 1 is the next run, or the state that replaces it: Waiting (a claimed run
 * in its start delay, with "Starts by" under it), Running, Paused (or paused
 * after N failures), Never runs. Line 2 is the last run, worded by how it
 * ended. A healthy job reads "in 3h / Last run 2h ago" in the muted colour;
 * only a state the user may act on takes a colour, and its reason is the hover
 * text.
 */
export function JobWhen({ job: j }: { job: CronJob }) {
  const waitingUntil = runWaitingUntil(j)
  const note = backoffNote(j)
  let now: ReactNode
  if (waitingUntil !== null) {
    now = <span className="block truncate text-text" title={i18nT('pages.schedulePage.waiting_to_start_hint')} data-testid="cron-waiting-badge">{i18nT('pages.schedulePage.waiting_to_start')}</span>
  } else if (j.is_running) {
    now = (
      <span className="flex items-center gap-1.5 text-ok-text">
        <span aria-hidden="true" className="inline-block w-1.5 h-1.5 shrink-0 rounded-full bg-ok motion-safe:animate-pulse" />
        <span className="truncate">{i18nT('pages.schedulePage.running')}</span>
      </span>
    )
  } else if (!j.enabled) {
    now = isAutoPaused(j)
      ? <span className="block whitespace-normal leading-tight text-danger-text">{i18nT('pages.membersPage.schedule_state_auto_paused', { count: j.consecutive_failures })}</span>
      : <span className="block truncate text-warn-text">{i18nT('pages.schedulePage.paused')}</span>
  } else if (j.never_runs) {
    now = <span className="block whitespace-normal leading-tight text-warn-text" title={i18nT('pages.schedulePage.never_runs_hint')} data-testid="cron-never-runs-badge">{i18nT('pages.schedulePage.never_runs')}</span>
  } else {
    now = <span className="text-text"><NextRunIn ts={j.next_run_ts} /></span>
  }

  let last: ReactNode = null
  if (waitingUntil !== null) {
    last = <span className="block whitespace-normal text-[11px] leading-tight" data-testid="cron-waiting-starts-by">{i18nT('pages.schedulePage.starts_by', { time: fmtTime(waitingUntil) })}</span>
  } else if (j.never_runs && j.enabled) {
    last = <span className="block whitespace-normal text-[11px] leading-tight text-warn-text" data-testid="cron-never-runs-note">{i18nT('pages.schedulePage.never_runs_note')}</span>
  } else if (j.is_running) {
    if (j.running_since) last = <span className="block truncate text-[11px]">{i18nT('pages.schedulePage.started_at', { time: fmtAgo(j.running_since) })}</span>
  } else if (j.last_run_ts) {
    const time = fmtAgo(j.last_run_ts)
    last = j.last_status !== 'error'
      ? <span className="block truncate text-[11px]" title={j.last_result || ''}>{i18nT('pages.schedulePage.last_ran_at', { time })}</span>
      : isPartlyBlocked(j)
        ? <span className="block truncate text-[11px] text-warn-text" title={`${i18nT('pages.schedulePage.partial_hint')}\n${j.last_error || ''}`}>{i18nT('pages.schedulePage.partly_blocked_at', { time })}</span>
        : isCancelledByUser(j)
          ? <span className="block truncate text-[11px] text-warn-text" title={j.last_error || ''} data-testid="cron-cancelled-badge">{i18nT('pages.schedulePage.cancelled_at', { time })}</span>
          // No title: `last_error` is error text, and a hover-only error is no
          // surface at all. The job's panel shows it with its hand-off.
          : <span className="block truncate text-[11px] text-danger-text" data-testid="cron-failed-note">{i18nT('pages.schedulePage.failed_at', { time })}</span>
  }

  return (
    <>
      {now}
      {last}
      {/* Retry telemetry for the LAST run only, and only when
          `last_retry_run_ts` matches the run this row reports: a cancelled run
          advances `last_run_ts` without overwriting the count, so without the
          comparison a completed run's retries would read as the cancelled
          run's. The note wraps: "Retried 3 ti..." carries nothing. */}
      {!j.is_running && !!j.last_retry_count && j.last_retry_run_ts === j.last_run_ts && (
        <span className="block whitespace-normal text-[11px] leading-tight">
          {i18nT('pages.schedulePage.retried_n_times', { count: j.last_retry_count })}
        </span>
      )}
      {note && <span className="block whitespace-normal text-[11px] leading-tight text-warn-text">{note}</span>}
    </>
  )
}
