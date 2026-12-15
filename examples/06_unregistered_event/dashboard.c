/*
 * Dashboard: subscribes to the battery server.  On QNX 7 it was enough to put
 * a sigevent into the message.  QNX 8.0 accepts only events registered with
 * MsgRegisterEvent(), so after the port this program waits for ever.
 */
#include "notify.h"

int main(void)
{
    sub_t sub = { .type = MSG_SUBSCRIBE };
    struct _pulse pulse;
    int chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int self = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    int battery = name_open("battery", 0);

    SIGEV_PULSE_INIT(&sub.event, self, 10, _PULSE_CODE_MINAVAIL, 12);
#ifdef FIXED
    if (MsgRegisterEvent(&sub.event, battery) == -1)
        perror("MsgRegisterEvent");
#endif
    MsgSend(battery, &sub, sizeof sub, NULL, 0);
    MsgReceivePulse(chid, &pulse, sizeof pulse, NULL);
    printf("dashboard: battery at %d %%\n", pulse.value.sival_int);
    return EXIT_SUCCESS;
}
