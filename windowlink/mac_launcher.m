// Keep the app that macOS authorizes and the process that captures/input-controls identical.
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <dlfcn.h>
#import <unistd.h>

#ifdef WINDOWLINK_PACKAGED
static BOOL prepareOnlineRuntime(NSString *resources, NSString *target, BOOL interactive) {
    NSFileManager *files = NSFileManager.defaultManager;
    if ([files fileExistsAtPath:[target stringByAppendingPathComponent:@".ready"]])
        return YES;
    if (interactive) {
        [NSApplication sharedApplication];
        [NSApp activateIgnoringOtherApps:YES];
        NSAlert *confirm = [[NSAlert alloc] init];
        confirm.messageText = @"首次使用 WindowLink";
        confirm.informativeText = @"需要从 GitHub 和 PyPI 下载并校验运行环境。完成后，局域网远控可以离线使用。";
        [confirm addButtonWithTitle:@"下载安装"];
        [confirm addButtonWithTitle:@"取消"];
        if ([confirm runModal] != NSAlertFirstButtonReturn) return NO;
    }
    NSString *log = [NSTemporaryDirectory() stringByAppendingPathComponent:
                     [NSString stringWithFormat:@"WindowLink-install-%@.log", NSUUID.UUID.UUIDString]];
    if (![files createFileAtPath:log contents:nil attributes:@{NSFilePosixPermissions:@0600}]) return NO;
    NSFileHandle *output = [NSFileHandle fileHandleForWritingAtPath:log];
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:@"/bin/sh"];
    task.arguments = @[[resources stringByAppendingPathComponent:@"online/prepare-macos.sh"], target];
    task.standardOutput = output;
    task.standardError = output;
    NSError *error = nil;
    BOOL started = [task launchAndReturnError:&error];
    if (started && interactive) {
        NSAlert *progress = [[NSAlert alloc] init];
        progress.messageText = @"正在安装 WindowLink 运行环境";
        progress.informativeText = @"正在下载并验证依赖，耗时取决于网络速度。";
        NSProgressIndicator *bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(0, 0, 240, 16)];
        bar.indeterminate = YES;
        [bar startAnimation:nil];
        progress.accessoryView = bar;
        [progress addButtonWithTitle:@"请稍候"].enabled = NO;
        NSModalSession session = [NSApp beginModalSessionForWindow:progress.window];
        while (task.running) {
            [NSApp runModalSession:session];
            [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.1]];
        }
        [NSApp endModalSession:session];
        [progress.window orderOut:nil];
    }
    if (started) [task waitUntilExit];
    [output closeFile];
    if (started && task.terminationStatus == 0) {
        [files removeItemAtPath:log error:nil];
        return YES;
    }
    NSLog(@"WindowLink 安装失败，日志位于 %@", log);
    if (interactive) {
        NSAlert *failure = [[NSAlert alloc] init];
        failure.messageText = @"运行环境未安装完成";
        failure.informativeText = [NSString stringWithFormat:@"检查网络后重新打开 WindowLink 可重试。日志位于 %@", log];
        [failure runModal];
    }
    return NO;
}
#endif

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
        NSString *pythonBase = resources;
        NSString *runtimeID = info[@"WindowLinkOnlineRuntime"];
        if (runtimeID) {
            NSURL *support = [NSFileManager.defaultManager URLsForDirectory:NSApplicationSupportDirectory
                                                                  inDomains:NSUserDomainMask].firstObject;
            pythonBase = [[support.path stringByAppendingPathComponent:@"WindowLink/runtimes"]
                          stringByAppendingPathComponent:runtimeID];
            BOOL interactive = !(argc == 2 && strcmp(argv[1], "--check-runtime") == 0);
            if (!prepareOnlineRuntime(resources, pythonBase, interactive)) return 1;
        }
        library = [pythonBase stringByAppendingPathComponent:library];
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
        NSString *interpreter = [pythonBase stringByAppendingPathComponent:info[@"WindowLinkPythonExecutable"]];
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
