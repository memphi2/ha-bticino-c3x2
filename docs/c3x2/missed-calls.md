# Missed calls

With live video enabled, **Missed calls** counts missed outdoor calls still
in the visitor history. The count falls when those visits expire. Opening a
visit does not mark it as read. Saving images is optional.

The status applies to this station. Another indoor station or its app can
answer the same ring without this station receiving an answer signal.
A missed call here cannot establish that nobody answered in the building.

Use the count for a dashboard and the event for a notification. A count
can decrease during cleanup even if nobody has viewed the history.

For notifications, select **Missed call** in the device triggers of the
outdoor unit. Its **Call outcome** entity reports `missed` once for a fresh
visit. Its `call_id` identifies the visit and `unit` the entrance. A visit
whose entrance stayed unknown has no missed-call event. Loading the history restores the count without sending alerts.

Home Assistant must observe the ring for this station and its return to
idle on the same connection. An answer, an interrupted observation, a
handover without a clear end or conflicting evidence prevents a missed-call
alert. A free display alone does not rule out a missed call. If the display
was busy earlier in the same ring, the visitor's outcome stays unknown
unless an answer was observed.

## Choose the right automation trigger

Use **Missed call** for one notification per confirmed missed visit.
The counter can fall as history expires, so a change in its value alone
does not identify a new missed call. See [visitor history](2-use.md#visitor-images-and-history)
for saved media and retention.
