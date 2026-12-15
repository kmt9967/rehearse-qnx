/* Map service: serves tiles.  Sometimes it wants the current position. */
#include "vehicle.h"

int main(void)
{
    name_attach_t *self = name_attach(NULL, "map", 0);
    if (self == NULL) {
        perror("name_attach");
        return EXIT_FAILURE;
    }
    int nav = -1, position = 0;
    for (int served = 0; served < 2; ) {
        recv_t r;
        rcvid_t rcvid = MsgReceive(self->chid, &r, sizeof r, NULL);
        if (rcvid == 0)                  /* pulse: clients come and go */
            continue;
        if (r.type == MSG_START) {       /* a display asks for a redraw */
            MsgReply(rcvid, EOK, NULL, 0);
#ifndef FIXED
            if (nav == -1)
                nav = name_open("navigation", 0);
            position = ask(nav, MSG_POSITION, 0);       /* server -> server */
#endif
            printf("map: redraw around tile %d\n", position);
        } else {
            msg_t tiles = { MSG_ROUTE, r.msg.value * 4 };
            position = r.msg.value;      /* the fix: learn it from the client */
            MsgReply(rcvid, EOK, &tiles, sizeof tiles);
        }
        served++;
    }
    return EXIT_SUCCESS;
}
