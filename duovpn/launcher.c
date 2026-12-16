/* duovpn.app 的執行檔：在 App 自己的程序裡執行 Python（而不是 exec 成 Python.app），
 * 讓 macOS 把選單列圖示認成 duovpn。路徑在建立 App 時以 -D 帶入。 */
#include <Python.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    (void)argc;
    char path[8192];
    const char *old = getenv("PATH");
    snprintf(path, sizeof path, "%s:%s", DUOVPN_BREW_BIN, old ? old : "/usr/bin:/bin");
    setenv("PATH", path, 1);
    freopen(DUOVPN_LOG, "a", stdout);
    freopen(DUOVPN_LOG, "a", stderr);

    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    /* 指向 venv 的 python：Python 會讀它旁邊的 pyvenv.cfg，載入 venv 裡的 rumps / keyring / duovpn */
    PyStatus status = PyConfig_SetBytesString(&config, &config.executable, DUOVPN_PYTHON);
    if (!PyStatus_Exception(status)) {
        char *args[] = {argv[0], "-u", "-m", "duovpn.menubar"};
        status = PyConfig_SetBytesArgv(&config, 4, args);
    }
    if (!PyStatus_Exception(status))
        status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status))
        Py_ExitStatusException(status);
    return Py_RunMain();
}
