#ifndef C3X2_AV_OWNER_H
#define C3X2_AV_OWNER_H

#include <gst/gst.h>

/* Media adapter for the station's existing peer. It creates no pipeline,
 * copies no media and changes no pairing.
 *
 * AM listens at c3x2_am_address(base, "av"). All packets are JSON in one
 * SOCK_SEQPACKET (maximum 98304 bytes). SO_PEERCRED must match our uid.
 * AV sends hello; AM supplies its fresh 32-hex instance. Before a call, AM
 * atomically writes private local-am-capture with instance, pid, mode, kind,
 * target_confirmed, entrance, native_capture_id (32 hex), and optional
 * what77_request_id. Confirmed targets use true + the unit's address (entrance="20", "21", "20#2"). An incoming
 * call may initially use false + entrance="" until its caller is known.
 * The factory observer consumes that capture ID once, for one new peer.
 *
 * prepare: native_capture_id (marker is the authoritative preparation).
 * bind: owner_id, epoch (32 hex), generation>0, native_capture_id; all four
 *       must match AM's private local-am-owner lease AND the same capture's
 *       local-am-capture marker with target_confirmed. A pending tag grants
 *       no ownership.
 * message: the same identity plus message: the JSON command as received. Only
 *          webrtc.setRemoteSdp / setRemoteIce are accepted. They are
 *          passed on unchanged.
 * close: the same identity. Fences and stops only this exact peer. AM retains
 *        responsibility for its normal full-pipeline/call teardown.
 *
 * Events: bound, buffer, offer, answer, ice, remote_applied, connected,
 * incoming, reply, retired, failed. Every event identifies its capture;
 * after bind it also carries the immutable owner/epoch/generation.
 * Buffer/incoming/reply keep the received JSON as message. Before bind,
 * normal callbacks and global control are left alone. Buffer
 * alone goes to our AM adapter, once. Local copies of SDP/ICE are bounded and
 * held for later bind while the notifications are still published.
 * A global remote setter or foreign target withdraws observation without
 * stopping that unclaimed peer; it can never be locally adopted afterward.
 * A prepared peer takes no STUN or TURN server: its session stays on the LAN.
 * remote_applied is observed on that peer's remote-description property;
 * a JSON RPC acknowledgement is never used as media readiness evidence.
 * failed fences callbacks immediately. retired is emitted separately only
 * after actual peer NULL/destruction, never merely when close was requested.
 * Closing before factory creation fences its later matching factory too;
 * AV cannot prove that a call not yet observed will never create a peer.
 * A reconnect may repeat a proven retired event, but replays no operation.
 */
#define C3X2_AV_OWNER_PACKET_MAX 98304u
#define C3X2_AV_OWNER_SDP_MAX 49152u

/* Called by the opt-in AV preload. No work occurs without a private base. */
void c3x2_av_owner_init(const char *base);
void c3x2_av_owner_register(GstElement *element, const gchar *name);

#endif
