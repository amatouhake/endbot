// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

// The last guard of the runtime process (#306 Q-B3k). An error that nothing caught, or a rejected promise that
// nothing handled, ended the process with every Bot. It is written down and the runtime goes on. Errors that keep
// coming mean the runtime is not sound: it then gives up, and whoever supervises it starts it again.

export const GUARD_LIMIT = 5
export const GUARD_WINDOW_MS = 60_000

function describe (reason) {
  try {
    if (reason instanceof Error) return { error: String(reason.message), stack: String(reason.stack ?? reason) }
    return { error: String(reason), stack: null }
  } catch {
    // A value that cannot even be turned into text.
    return { error: 'an error that could not be described', stack: null }
  }
}

// `target` is the process, or a stand-in with `on` and `off`. `write` takes one line. `onGiveUp` runs once, at the
// error that reaches the limit inside the window. Returns the function that removes the guard.
export function installProcessGuard ({
  target = process,
  write = line => process.stderr.write(`${line}\n`),
  onGiveUp,
  limit = GUARD_LIMIT,
  windowMs = GUARD_WINDOW_MS,
  now = Date.now
}) {
  let recent = []
  let gaveUp = false
  const record = (kind, reason) => {
    // Nothing here may throw: an error in this handler would end the process after all.
    try {
      const at = now()
      recent = recent.filter(time => at - time < windowMs)
      recent.push(at)
      const givingUp = !gaveUp && recent.length >= limit
      try {
        write(JSON.stringify({ event: 'endbot_runtime_error', kind, ...describe(reason), recent: recent.length, limit }))
        if (givingUp) write(JSON.stringify({ event: 'endbot_runtime_giving_up', errors: recent.length, windowMs }))
      } catch {}
      if (givingUp) {
        gaveUp = true
        onGiveUp()
      }
    } catch {}
  }
  const exception = error => record('uncaught_exception', error)
  const rejection = reason => record('unhandled_rejection', reason)
  target.on('uncaughtException', exception)
  target.on('unhandledRejection', rejection)
  return () => {
    target.off('uncaughtException', exception)
    target.off('unhandledRejection', rejection)
  }
}
