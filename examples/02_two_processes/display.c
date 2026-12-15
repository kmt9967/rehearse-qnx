/* Display: asks the map service to redraw. */
#include "vehicle.h"

int main(void)
{
    int map = name_open("map", 0);
    if (map == -1) {
        perror("display: name_open");
        return EXIT_FAILURE;
    }
    ask(map, MSG_START, 0);
    puts("display: redraw requested");
    return EXIT_SUCCESS;
}
