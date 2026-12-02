// Keep the app that macOS authorizes and the process that captures/input-controls identical.
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <dlfcn.h>
#import <unistd.h>

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc == 2 && strcmp(argv[1], "--permission-status") == 0) {
            printf("%d %d\n", CGPreflightScreenCaptureAccess(), AXIsProcessTrusted());
            return 0;
        }
        NSDictionary *info = NSBundle.mainBundle.infoDictionary;
        NSString *runtime = info[@"WindowLinkRuntime"];
        NSString *library = info[@"WindowLinkPythonLibrary"];
#ifdef WINDOWLINK_PACKAGED
        NSString *resources = NSBundle.mainBundle.resourcePath;
        runtime = [resources stringByAppendingPathComponent:runtime];
        library = [resources stringByAppendingPathComponent:library];
#endif
        if (!runtime || !library || chdir(runtime.fileSystemRepresentation) != 0) {
            NSLog(@"WindowLink 运行目录不可用");
            return 1;
        }
        void *python = dlopen(library.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL);
        int (*pythonMain)(int, char **) = python ? dlsym(python, "Py_BytesMain") : NULL;
        if (!pythonMain) {
            NSLog(@"WindowLink 无法加载 Python: %s", dlerror());
            return 1;
        }
#ifdef WINDOWLINK_PACKAGED
        NSString *interpreter = [resources stringByAppendingPathComponent:info[@"WindowLinkPythonExecutable"]];
#else
        NSString *interpreter = [runtime stringByAppendingPathComponent:@".venv/bin/python"];
#endif
        unsetenv("__PYVENV_LAUNCHER__");
#ifdef WINDOWLINK_PACKAGED
        if (argc == 2 && strcmp(argv[1], "--check-runtime") == 0) {
            char *test[] = {(char *)interpreter.fileSystemRepresentation, "-E", "-s", "-B", "-c",
                            "from windowlink.__main__ import QApplication, QWidget, video; "
                            "app = QApplication([]); window = QWidget(); assert window.winId(); "
                            "assert video.supports_codec('w', video.VIDEOTOOLBOX); "
                            "assert video.supports_codec('r', 'h264'); "
                            "print('Packaged Qt and H.264 runtime verified')", NULL};
            return pythonMain(6, test);
        }
        char *args[] = {(char *)interpreter.fileSystemRepresentation, "-E", "-s", "-B", "-m", "windowlink", NULL};
        if (argc == 2 && strcmp(argv[1], "--show") == 0) {
            char *show[] = {args[0], "-E", "-s", "-B", "-m", "windowlink", "--show", NULL};
            return pythonMain(7, show);
        }
        return pythonMain(6, args);
#else
        char *args[] = {(char *)interpreter.fileSystemRepresentation, "-E", "-s", "-m", "windowlink", NULL};
        return pythonMain(5, args);
#endif
    }
}
