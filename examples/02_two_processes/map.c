/* Map service: serves tiles, and redraws the screen around the vehicle. */
#include "vehicle.h"

int main(void)
{
    name_attach_t *self = name_attach(NULL, "map", 0);
    if (self == NULL) {
        perror("map: name_attach");
        return EXIT_FAILURE;
    }
    int position = 0;                    /* 0: not known yet */
    for (;;) {
        recv_t r;
        rcvid_t rcvid = MsgReceive(self->chid, &r, sizeof r, NULL);
        if (rcvid == 0)                  /* pulse: a client disconnected */
            continue;
        if (r.type == MSG_ROUTE) {       /* navigation asks for tiles */
            position = r.msg.value;
            msg_t tiles = { MSG_ROUTE, position * 4 };
            MsgReply(rcvid, EOK, &tiles, sizeof tiles);
        } else {                         /* the display asks for a redraw */
            MsgReply(rcvid, EOK, NULL, 0);
#ifndef FIXED
            if (position == 0)           /* server -> server: the bug */
                position = ask(name_open("navigation", 0), MSG_POSITION, 0);
#endif
            printf("map: redraw around tile %d\n", position);
        }
    }
}
