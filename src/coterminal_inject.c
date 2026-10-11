#include <stdio.h>
#include <stdlib.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <termios.h>

int main(int argc, char *argv[]) {
    if (argc < 3) {
        fprintf(stderr, "Usage: %s <pts_device> <text>\n", argv[0]);
        return 1;
    }
    const char *pts_path = argv[1];
    const char *text = argv[2];
    int fd = open(pts_path, O_WRONLY);
    if (fd < 0) {
        perror("open pts");
        return 2;
    }
    for (const char *p = text; *p; p++) {
        if (ioctl(fd, TIOCSTI, p) < 0) {
            perror("ioctl TIOCSTI");
            close(fd);
            return 3;
        }
    }
    char nl = '\n';
    ioctl(fd, TIOCSTI, &nl);
    close(fd);
    return 0;
}
