#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <termios.h>

static int write_bytes(int fd, const char *bytes, size_t len) {
    for (size_t i = 0; i < len; i++) {
        if (ioctl(fd, TIOCSTI, &bytes[i]) < 0) {
            perror("ioctl TIOCSTI");
            return -1;
        }
    }
    return 0;
}

static const char* key_to_sequence(const char *name, size_t *out_len) {
    if (strcasecmp(name, "up") == 0) {
        *out_len = 3;
        return "\x1b[A";
    } else if (strcasecmp(name, "down") == 0) {
        *out_len = 3;
        return "\x1b[B";
    } else if (strcasecmp(name, "right") == 0) {
        *out_len = 3;
        return "\x1b[C";
    } else if (strcasecmp(name, "left") == 0) {
        *out_len = 3;
        return "\x1b[D";
    } else if (strcasecmp(name, "enter") == 0 || strcasecmp(name, "return") == 0) {
        *out_len = 1;
        return "\r";
    } else if (strcasecmp(name, "space") == 0) {
        *out_len = 1;
        return " ";
    } else if (strcasecmp(name, "tab") == 0) {
        *out_len = 1;
        return "\t";
    } else if (strcasecmp(name, "escape") == 0 || strcasecmp(name, "esc") == 0) {
        *out_len = 1;
        return "\x1b";
    } else if (strcasecmp(name, "backspace") == 0) {
        *out_len = 1;
        return "\x7f";
    }
    return NULL;
}

static int inject_key_name(int fd, const char *name, int repeat) {
    size_t seq_len = 0;
    const char *seq = key_to_sequence(name, &seq_len);
    if (!seq) {
        fprintf(stderr, "Unknown key name: %s\n", name);
        return -1;
    }
    for (int r = 0; r < repeat; r++) {
        if (write_bytes(fd, seq, seq_len) < 0) {
            return -1;
        }
        if (repeat > 1) {
            usleep(20000); // 20ms between repeated keys
        }
    }
    return 0;
}

static int inject_keys_csv(int fd, const char *csv) {
    char *buf = strdup(csv);
    if (!buf) return -1;
    char *token = strtok(buf, ",");
    while (token) {
        // Trim whitespace
        while (*token == ' ' || *token == '\t') token++;
        char *end = token + strlen(token) - 1;
        while (end > token && (*end == ' ' || *end == '\t')) {
            *end = '\0';
            end--;
        }
        if (*token) {
            if (inject_key_name(fd, token, 1) < 0) {
                free(buf);
                return -1;
            }
            usleep(25000); // 25ms between sequence keys for TUI stability
        }
        token = strtok(NULL, ",");
    }
    free(buf);
    return 0;
}

int main(int argc, char *argv[]) {
    if (argc < 3) {
        fprintf(stderr, "Usage:\n");
        fprintf(stderr, "  %s <pts_device> <text>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --no-enter <text>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --key <key_name> [--repeat N]\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --keys <key1,key2,...>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --raw <escaped_string>\n", argv[0]);
        fprintf(stderr, "Keys supported: up, down, left, right, enter, space, tab, esc, backspace\n");
        return 1;
    }

    const char *pts_path = argv[1];
    int fd = open(pts_path, O_WRONLY);
    if (fd < 0) {
        perror("open pts");
        return 2;
    }

    int ret = 0;
    int append_enter = 1;
    int arg_idx = 2;

    while (arg_idx < argc) {
        if (strcmp(argv[arg_idx], "--no-enter") == 0) {
            append_enter = 0;
            arg_idx++;
        } else if (strcmp(argv[arg_idx], "--key") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing key name after --key\n");
                close(fd);
                return 1;
            }
            const char *kname = argv[arg_idx + 1];
            int repeat = 1;
            arg_idx += 2;
            if (arg_idx + 1 < argc && strcmp(argv[arg_idx], "--repeat") == 0) {
                repeat = atoi(argv[arg_idx + 1]);
                if (repeat < 1) repeat = 1;
                arg_idx += 2;
            }
            if (inject_key_name(fd, kname, repeat) < 0) {
                ret = 3;
                break;
            }
            append_enter = 0; // Explicit key mode does not append enter automatically
        } else if (strcmp(argv[arg_idx], "--keys") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing keys after --keys\n");
                close(fd);
                return 1;
            }
            const char *csv = argv[arg_idx + 1];
            arg_idx += 2;
            if (inject_keys_csv(fd, csv) < 0) {
                ret = 3;
                break;
            }
            append_enter = 0; // Keys sequence handles its own enter
        } else if (strcmp(argv[arg_idx], "--raw") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing raw string after --raw\n");
                close(fd);
                return 1;
            }
            const char *raw = argv[arg_idx + 1];
            arg_idx += 2;
            // Parse escaped characters
            for (size_t i = 0; raw[i]; i++) {
                char ch = raw[i];
                if (ch == '\\' && raw[i+1]) {
                    i++;
                    if (raw[i] == 'e') ch = '\x1b';
                    else if (raw[i] == 'r') ch = '\r';
                    else if (raw[i] == 'n') ch = '\n';
                    else if (raw[i] == 't') ch = '\t';
                    else if (raw[i] == '\\') ch = '\\';
                    else if (raw[i] == '0') ch = '\0';
                }
                if (ioctl(fd, TIOCSTI, &ch) < 0) {
                    perror("ioctl TIOCSTI");
                    ret = 3;
                    break;
                }
            }
            append_enter = 0;
        } else {
            // Positional text argument
            const char *text = argv[arg_idx];
            arg_idx++;
            for (const char *p = text; *p; p++) {
                if (ioctl(fd, TIOCSTI, p) < 0) {
                    perror("ioctl TIOCSTI");
                    ret = 3;
                    break;
                }
            }
            if (ret != 0) break;
            if (append_enter) {
                // Send Carriage Return '\r' (0x0D).
                // In raw mode, '\r' is the keyboard Enter key and triggers submit.
                // In canonical mode, ICRNL automatically converts '\r' to '\n'.
                char cr = '\r';
                if (ioctl(fd, TIOCSTI, &cr) < 0) {
                    perror("ioctl TIOCSTI enter");
                    ret = 3;
                    break;
                }
            }
        }
    }

    close(fd);
    return ret;
}
