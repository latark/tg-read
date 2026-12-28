/*
 * tg-keyguard — хранитель ключа сессии Telegram для tg-read.
 *
 * Единственная программа в ACL записи «tg-read» в Связке ключей: только она читает ключ без окна macOS (остальные —
 * security, python, любой другой код — получают окно с запросом пароля Связки). Ключ она не печатает и не пишет на диск:
 * читает один раз, передаёт процессу tg_readd.py по каналу (fd 3) и обнуляет у себя.
 *
 * Работает только как задание launchd (LaunchAgent local.tg-read.daemon): proof — launch_activate_socket() для сокета
 * "clients" из plist; вне launchd он возвращает ошибку, и хранитель выходит, ничего не прочитав. Родительский процесс и
 * переменные окружения не проверяются (их можно подделать). Запущенное «чужим» заданием launchd, хранитель всё равно
 * исполняет только корневые, зафиксированные в коде пути (INSTALL_ROOT): окружение и аргументы игнорируются, дочерний
 * процесс получает чистое окружение, а ключ — только по каналу.
 *
 * Окон не показывает: SecKeychainSetUserInteractionAllowed(false). Если ACL не доверяет этому бинарнику (его обновили),
 * чтение падает, хранитель пишет причину и выходит с кодом 0 (launchd не перезапускает): нужно `tg-readd lock-key`.
 *
 * Сборка и подпись (install/install.py): clang -O2 -framework Security -framework CoreFoundation, затем
 * codesign -s - -o runtime (ad-hoc, hardened runtime, без get-task-allow и без разрешения DYLD-переменных).
 */
#include <CoreFoundation/CoreFoundation.h>
#include <Security/Security.h>
#include <errno.h>
#include <fcntl.h>
#include <launch.h>
#include <pwd.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/ptrace.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef INSTALL_ROOT
#define INSTALL_ROOT "/usr/local/opt/tg-readd"
#endif
#ifndef PYTHON_PATH  /* переопределяют только тестовые сборки (-D…); боевая сборка install.py флагов -D не передаёт */
#define PYTHON_PATH INSTALL_ROOT "/python/bin/python3"
#endif
#ifndef SCRIPT_PATH
#define SCRIPT_PATH INSTALL_ROOT "/lib/tg_readd.py"
#endif
#ifndef SERVICE_NAME
#define SERVICE_NAME "tg-read"
#endif
#define SERVICE SERVICE_NAME
#define KEY_MAX 8192

static volatile pid_t child_pid = 0;

static void relay(int sig) {
    if (child_pid > 0) kill(child_pid, sig);
}

static void die(int code, const char *msg) {
    fprintf(stderr, "tg-keyguard: %s\n", msg);
    exit(code);
}

/* Путь и все его родители принадлежат root и не доступны на запись группе и другим: иначе пользователь мог бы подменить. */
#ifndef TEST_NO_ROOT_CHECK
static int root_only(const char *path) {
    char buf[1024];
    if (strlen(path) >= sizeof buf) return 0;
    strcpy(buf, path);
    for (;;) {
        struct stat st;
        if (lstat(buf, &st) != 0) return 0;
        if (st.st_uid != 0 || (st.st_mode & (S_IWGRP | S_IWOTH)) || S_ISLNK(st.st_mode)) return 0;
        char *slash = strrchr(buf, '/');
        if (!slash) return 0;
        if (slash == buf) {
            if (buf[1] == '\0') return 1;
            buf[1] = '\0';
        } else {
            *slash = '\0';
        }
    }
}
#endif

int main(void) {
    signal(SIGPIPE, SIG_IGN);
    struct rlimit nocore = {0, 0};
    setrlimit(RLIMIT_CORE, &nocore);
    ptrace(PT_DENY_ATTACH, 0, 0, 0); /* не даём присоединить отладчик (Mach-порт это не закрывает; см. README) */

    /* 1. Меня запустил launchd как задание с сокетом "clients" из plist */
    int *fds = NULL;
    size_t nfds = 0;
    int err = launch_activate_socket("clients", &fds, &nfds);
    if (err != 0 || nfds != 1) die(64, "запускается только как задание launchd (сокет «clients» из plist); ключ не читаю");
    int listen_fd = fds[0];
    free(fds);

    /* 2. Исполняемое — только корневое */
#ifndef TEST_NO_ROOT_CHECK
    if (!root_only(PYTHON_PATH) || !root_only(SCRIPT_PATH))
#else
    if (0)
#endif
        die(0, "процесс tg-read или Python не принадлежат root (или доступны на запись другим): не запускаю; переустановка — install/install.py");

    struct passwd *pw = getpwuid(getuid());
    if (!pw || !pw->pw_name || !pw->pw_dir) die(0, "не определён пользователь");

    /* 3. Ключ из Связки без окон */
    char key[KEY_MAX];
    CFIndex klen;
#ifdef TEST_KEY  /* только тестовая сборка: поддельная Связка */
    klen = (CFIndex)strlen(TEST_KEY);
    memcpy(key, TEST_KEY, (size_t)klen);
#else
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    SecKeychainSetUserInteractionAllowed(false);
#pragma clang diagnostic pop
    CFStringRef service = CFStringCreateWithCString(NULL, SERVICE, kCFStringEncodingUTF8);
    CFStringRef account = CFStringCreateWithCString(NULL, pw->pw_name, kCFStringEncodingUTF8);
    const void *keys[] = {kSecClass, kSecAttrService, kSecAttrAccount, kSecReturnData, kSecMatchLimit};
    const void *vals[] = {kSecClassGenericPassword, service, account, kCFBooleanTrue, kSecMatchLimitOne};
    CFDictionaryRef query = CFDictionaryCreate(NULL, keys, vals, 5, &kCFTypeDictionaryKeyCallBacks,
                                               &kCFTypeDictionaryValueCallBacks);
    CFTypeRef result = NULL;
    OSStatus st = SecItemCopyMatching(query, &result);
    CFRelease(query);
    CFRelease(service);
    CFRelease(account);
    if (st == errSecItemNotFound) die(0, "записи tg-read в Связке нет: войдите — tg-readd login");
    if (st != errSecSuccess || !result || CFGetTypeID(result) != CFDataGetTypeID()) {
        char msg[200];
        snprintf(msg, sizeof msg,
                 "ACL записи не доверяет этому бинарнику или чтение запрещено (OSStatus %d): ключ не получен, окон нет; "
                 "после обновления — tg-readd lock-key", (int)st);
        die(0, msg);
    }
    klen = CFDataGetLength((CFDataRef)result);
    if (klen <= 0 || klen >= KEY_MAX) die(0, "запись повреждена");
    memcpy(key, CFDataGetBytePtr((CFDataRef)result), (size_t)klen);
    CFRelease(result);
#endif

    /* 4. Дочерний процесс: ключ — по каналу (fd 3), сокет клиентов — fd 4, окружение чистое.
     * Под launchd сокет приходит как fd 3, а pipe() легко даёт 4 и 5: раздача dup2 «в лоб» затёрла бы сокет. Поэтому сначала
     * всё переносится на номера ≥10 (F_DUPFD_CLOEXEC), и только потом раздаётся на 3 и 4. */
    int pfd[2];
    if (pipe(pfd) != 0) die(1, "pipe");
    int key_rd = fcntl(pfd[0], F_DUPFD_CLOEXEC, 10);
    int sock_hi = fcntl(listen_fd, F_DUPFD_CLOEXEC, 10);
    if (key_rd < 0 || sock_hi < 0) die(1, "fcntl(F_DUPFD_CLOEXEC)");
    close(pfd[0]);
    close(listen_fd);
    pid_t pid = fork();
    if (pid < 0) die(1, "fork");
    if (pid == 0) {
        if (dup2(key_rd, 3) != 3 || dup2(sock_hi, 4) != 4) _exit(126); /* dup2 снимает CLOEXEC с 3 и 4 */
        for (int fd = 5; fd < 1024; fd++) close(fd);
        char home[1100], user[300];
        snprintf(home, sizeof home, "HOME=%s", pw->pw_dir);
        snprintf(user, sizeof user, "USER=%s", pw->pw_name);
        char *envp[] = {"PATH=/usr/bin:/bin", "LANG=en_US.UTF-8", home, user, NULL};
        char *argv[] = {PYTHON_PATH, "-I", SCRIPT_PATH, "serve", "--guarded", "--key-fd", "3", "--listen-fd", "4",
                        "--supervised", NULL};
        execve(PYTHON_PATH, argv, envp);
        _exit(127);
    }
    child_pid = pid;
    close(key_rd);
    close(sock_hi);
    ssize_t off = 0;
    while (off < klen) {
        ssize_t n = write(pfd[1], key + off, (size_t)(klen - off));
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        off += n;
    }
    close(pfd[1]);
    memset_s(key, sizeof key, 0, sizeof key);

    signal(SIGTERM, relay);
    signal(SIGINT, relay);
    signal(SIGHUP, relay);
    int status = 0;
    for (;;) {
        pid_t w = waitpid(pid, &status, 0);
        if (w == pid) break;
        if (w < 0 && errno != EINTR) break;
    }
    if (WIFEXITED(status)) {
        int code = WEXITSTATUS(status);
        if (code == 126 || code == 127) { /* не удалось раздать дескрипторы / запустить Python: перезапуск не поможет, цикл раз в 30 с не нужен */
            fprintf(stderr, "tg-keyguard: дочерний процесс не запустился (код %d): Python или tg_readd.py не запускаются — "
                            "переустановка; перезапусков не будет\n", code);
            return 0;
        }
        return code;
    }
    return 1; /* убит сигналом — сбой: launchd перезапустит (без окон) */
}
