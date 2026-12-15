/* Navigation service: knows the position, gets its tiles from the map service. */
#include "vehicle.h"

int main(void)
{
    name_attach_t *self = name_attach(NULL, "navigation", 0);
    int map = name_open("map", 0);
    if (self == NULL || map == -1) {
        perror("navigation: start-up");
        return EXIT_FAILURE;
    }
    int tiles = ask(map, MSG_ROUTE, 42);
    printf("navigation: %d tiles loaded\n", tiles);
    for (;;) {
        recv_t r;
        rcvid_t rcvid = MsgReceive(self->chid, &r, sizeof r, NULL);
        if (rcvid == 0)
            continue;
        msg_t here = { MSG_POSITION, 42 };
        MsgReply(rcvid, EOK, &here, sizeof here);
    }
}
