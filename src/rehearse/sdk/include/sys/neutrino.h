/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_NEUTRINO_H
#define _REHEARSE_SYS_NEUTRINO_H
#include <sys/types.h>
#include <sys/siginfo.h>
#include <time.h>
#ifdef __cplusplus
extern "C" {
#endif
#define _NTO_CHF_FIXED_PRIORITY 0x0001u
#define _NTO_CHF_UNBLOCK 0x0002u
#define _NTO_CHF_THREAD_DEATH 0x0004u
#define _NTO_CHF_DISCONNECT 0x0008u
#define _NTO_CHF_COID_DISCONNECT 0x0040u
#define _NTO_CHF_PRIVATE 0x1000u
#define _NTO_COF_CLOEXEC 0x0001u
#define _NTO_COF_NOEVENT 0x0800u
#define _NTO_SIDE_CHANNEL 0x40000000
#define SYSMGR_PID 1
#define SYSMGR_CHID 1
#define SYSMGR_COID _NTO_SIDE_CHANNEL
#define _PULSE_TYPE 0
#define _PULSE_SUBTYPE 0
#define _PULSE_CODE_UNBLOCK (-32)
#define _PULSE_CODE_DISCONNECT (-33)
#define _PULSE_CODE_THREADDEATH (-34)
#define _PULSE_CODE_COIDDEATH (-35)
#define _PULSE_CODE_MINAVAIL 0
#define _PULSE_CODE_MAXAVAIL 127
#define _NTO_MI_UNBLOCK_REQ 0x100
#define _NTO_TIMEOUT_SEND (1 << 4)
#define _NTO_TIMEOUT_RECEIVE (1 << 5)
#define _NTO_TIMEOUT_REPLY (1 << 6)
#define _NTO_TIMEOUT_NANOSLEEP (1 << 12)
#define _NTO_TIMEOUT_MUTEX (1 << 13)
#define _NTO_TIMEOUT_CONDVAR (1 << 14)
#define _NTO_TIMEOUT_JOIN (1 << 15)
#define _NTO_TIMEOUT_SEM (1 << 17)
struct _pulse {
    uint16_t type, subtype;
    int8_t code;
    uint8_t zero[3];
    union sigval value;
    int32_t scoid;
};
struct _msg_info {
    uint32_t nd, srcnd;
    pid_t pid;
    int32_t tid, chid, scoid, coid;
    int16_t priority, flags;
    ssize_t msglen, srcmsglen, dstmsglen;
    uint32_t type_id, reserved;
};
struct _itimer { uint64_t nsec, interval_nsec; };
typedef struct iovec { void *iov_base; size_t iov_len; } iov_t;
#define SETIOV(iov, a, n) ((iov)->iov_base = (void *)(a), (iov)->iov_len = (n))
int ChannelCreate(unsigned flags);
int ChannelDestroy(int chid);
int ConnectAttach(uint32_t nd, pid_t pid, int chid, unsigned index, int flags);
int ConnectDetach(int coid);
int ConnectServerInfo(pid_t pid, int coid, struct _msg_info *info);
long MsgSend(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long MsgSend_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long MsgSendnc(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long MsgSendv(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long MsgSendsv(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long MsgSendvs(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
int MsgSendPulse(int coid, int priority, int code, long value);
rcvid_t MsgReceive(int chid, void *msg, size_t bytes, struct _msg_info *info);
rcvid_t MsgReceivev(int chid, const iov_t *iov, size_t parts, struct _msg_info *info);
int MsgReceivePulse(int chid, void *pulse, size_t bytes, struct _msg_info *info);
int MsgReply(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int MsgReplyv(rcvid_t rcvid, long status, const iov_t *iov, size_t parts);
int MsgError(rcvid_t rcvid, int err);
ssize_t MsgRead(rcvid_t rcvid, void *msg, size_t bytes, size_t offset);
ssize_t MsgWrite(rcvid_t rcvid, const void *msg, size_t bytes, size_t offset);
int MsgInfo(rcvid_t rcvid, struct _msg_info *info);
int MsgRegisterEvent(struct sigevent *event, int coid);
int MsgUnregisterEvent(const struct sigevent *event);
int MsgDeliverEvent(rcvid_t rcvid, const struct sigevent *event);
timer_t TimerCreate(clockid_t id, const struct sigevent *event);
int TimerSettime(timer_t id, int flags, const struct _itimer *itime, struct _itimer *oitime);
int TimerDestroy(timer_t id);
int TimerTimeout(clockid_t id, int flags, const struct sigevent *notify,
                 const uint64_t *ntime, uint64_t *otime);
uint64_t ClockCycles(void);
int ThreadCtl(int cmd, void *data);
int nanospin_ns(unsigned long nsec);
#ifdef __cplusplus
}
#endif
#endif
