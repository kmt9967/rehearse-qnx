/* Battery server: tells a subscriber about a low battery with an event. */
#include "notify.h"

int main(void)
{
    recv_t r;
    rcvid_t rcvid;
    name_attach_t *self = name_attach(NULL, "battery", 0);
    while ((rcvid = MsgReceive(self->chid, &r, sizeof r, NULL)) == 0)
        ;
    MsgReply(rcvid, EOK, NULL, 0);
    if (MsgDeliverEvent(rcvid, &r.sub.event) == -1)    /* result often ignored */
        perror("battery: MsgDeliverEvent");
    return EXIT_SUCCESS;
}
