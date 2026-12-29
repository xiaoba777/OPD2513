#import <Cocoa/Cocoa.h>
#import <CommonCrypto/CommonDigest.h>
#import <Security/Security.h>
#import <sys/stat.h>

static NSString *const kDefaultRepo = @"UniXNU/UniXNU-iceland";
static NSString *const kRepoDefaultsKey = @"PadUpdaterGitHubRepo";
static NSString *const kPatKeychainService = @"com.unixnu.padupdater.github-pat";
static NSString *const kPatKeychainAccount = @"github";
static const unsigned long long kAvbBootExactBytes = 100663296ULL; // 96 MiB AVB 1.0
static NSString *const kProtectedWpaSha256 = @"1956f0a0f2955a7842cc9068404750ccff5f2afcdcb030c0ff15a36f268d39fd";

static NSArray<NSString *> *whitelistedApps(void) {
    return @[ @"一加平板3Pro控制台.app", @"帧率浮窗.app", @"一键切换安卓.app" ];
}

static NSString *loadGitHubPAT(void) {
    NSDictionary *q = @{
        (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
        (__bridge id)kSecAttrService: kPatKeychainService,
        (__bridge id)kSecAttrAccount: kPatKeychainAccount,
        (__bridge id)kSecReturnData: @YES,
        (__bridge id)kSecMatchLimit: (__bridge id)kSecMatchLimitOne,
    };
    CFTypeRef result = NULL;
    if (SecItemCopyMatching((__bridge CFDictionaryRef)q, &result) != errSecSuccess || !result) return nil;
    NSData *d = (__bridge_transfer NSData *)result;
    return [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding];
}

static BOOL saveGitHubPAT(NSString *pat) {
    NSDictionary *q = @{
        (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
        (__bridge id)kSecAttrService: kPatKeychainService,
        (__bridge id)kSecAttrAccount: kPatKeychainAccount,
    };
    SecItemDelete((__bridge CFDictionaryRef)q);
    if (!pat.length) return YES;
    NSMutableDictionary *add = [q mutableCopy];
    add[(__bridge id)kSecValueData] = [pat dataUsingEncoding:NSUTF8StringEncoding];
    add[(__bridge id)kSecAttrAccessible] = (__bridge id)kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly;
    return SecItemAdd((__bridge CFDictionaryRef)add, NULL) == errSecSuccess;
}

static NSString *sha256HexOfFile(NSString *path) {
    NSInputStream *stream = [NSInputStream inputStreamWithFileAtPath:path];
    if (!stream) return nil;
    [stream open];
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    uint8_t buf[65536]; NSInteger n;
    while ((n = [stream read:buf maxLength:sizeof(buf)]) > 0) CC_SHA256_Update(&ctx, buf, (CC_LONG)n);
    [stream close];
    if (n < 0) return nil;
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(digest, &ctx);
    NSMutableString *hex = [NSMutableString stringWithCapacity:64];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) [hex appendFormat:@"%02x", digest[i]];
    return hex;
}

static BOOL isValidSha256Hex(NSString *s) {
    if (s.length != 64) return NO;
    return [[s stringByTrimmingCharactersInSet:[NSCharacterSet characterSetWithCharactersInString:@"0123456789abcdefABCDEF"]] length] == 0;
}

static BOOL isValidBootImage(NSString *path, NSString **outReason) {
    unsigned long long fsize = [[[NSFileManager defaultManager] attributesOfItemAtPath:path error:nil] fileSize];
    if (fsize != kAvbBootExactBytes) {
        if (outReason) *outReason = [NSString stringWithFormat:@"大小不符: %llu B (要求 %llu B)", fsize, kAvbBootExactBytes];
        return NO;
    }
    NSFileHandle *fh = [NSFileHandle fileHandleForReadingAtPath:path];
    if (!fh) { if (outReason) *outReason = @"无法打开文件"; return NO; }
    NSData *head = [fh readDataOfLength:8];
    [fh seekToFileOffset:fsize - 64];
    NSData *foot = [fh readDataOfLength:4];
    [fh closeFile];
    BOOL ok = (head.length == 8 && memcmp(head.bytes, "ANDROID!", 8) == 0 && foot.length == 4 && memcmp(foot.bytes, "AVB0", 4) == 0);
    if (!ok && outReason) *outReason = @"ANDROID! 头或 AVB0 尾校验失败";
    return ok;
}
static BOOL isValidArm64MachO(NSString *path) {
    NSFileHandle *fh = [NSFileHandle fileHandleForReadingAtPath:path];
    if (!fh) return NO;
    NSData *head = [fh readDataOfLength:4]; [fh closeFile];
    if (head.length != 4) return NO;
    uint32_t m = 0; memcpy(&m, head.bytes, 4);
    return (m == 0xfeedfacf || m == 0xbebafeca || m == 0xcafebabe);
}

static BOOL ensurePrivateDir(NSString *path) {
    NSFileManager *fm = [NSFileManager defaultManager];
    if (![fm fileExistsAtPath:path]) return [fm createDirectoryAtPath:path withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions:@(0700)} error:nil];
    chmod(path.fileSystemRepresentation, 0700);
    return YES;
}

static NSString *stagingBaseDir(void) {
    NSString *sup = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/PadUpdater"];
    ensurePrivateDir(sup); return sup;
}

static NSView *makeCard(NSRect fr, CGFloat radius) {
    NSView *v = [[NSView alloc] initWithFrame:fr];
    v.wantsLayer = YES;
    v.layer.cornerRadius = radius;
    v.layer.masksToBounds = YES;
    v.layer.backgroundColor = [[NSColor controlBackgroundColor] colorWithAlphaComponent:0.42].CGColor;
    v.layer.borderWidth = 1.0;
    v.layer.borderColor = [[NSColor separatorColor] colorWithAlphaComponent:0.45].CGColor;
    return v;
}

@interface AppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate, NSURLSessionTaskDelegate>
@property (strong) NSWindow *window;
@property (strong) NSTextField *repoField;
@property (strong) NSSecureTextField *patField;
@property (strong) NSTextField *statusLabel;
@property (strong) NSTextField *remoteLabel;
@property (strong) NSTextField *wpaLabel;
@property (strong) NSTextField *bootStagedLabel;
@property (strong) NSTextField *artifactLabel;
@property (strong) NSTextField *changelogMetaLabel;
@property (strong) NSButton *checkBtn;
@property (strong) NSButton *stageBootBtn;
@property (strong) NSButton *dispatchBtn;
@property (strong) NSButton *listArtifactsBtn;
@property (strong) NSButton *dlArtifactBtn;
@property (strong) NSTextView *changelogView;
@property (strong) NSTextView *logView;
@property (copy) NSString *pendingBootURL;
@property (copy) NSString *pendingBootSha256;
@property (copy) NSString *pendingBootName;
@property (copy) NSString *pendingArtifactURL;
@property (copy) NSString *pendingArtifactName;
@end

@implementation AppDelegate

- (NSTextField *)makeLbl:(NSString *)t f:(NSRect)f sz:(CGFloat)sz b:(BOOL)b c:(NSColor *)c {
    NSTextField *l = [NSTextField labelWithString:t];
    l.frame = f;
    l.font = b ? [NSFont boldSystemFontOfSize:sz] : [NSFont systemFontOfSize:sz];
    l.textColor = c ?: [NSColor labelColor];
    l.lineBreakMode = NSLineBreakByTruncatingTail;
    return l;
}

- (NSButton *)makeBtn:(NSString *)t f:(NSRect)f a:(SEL)s {
    NSButton *b = [[NSButton alloc] initWithFrame:f];
    b.title = t; b.bezelStyle = NSBezelStyleRounded; b.target = self; b.action = s;
    return b;
}

- (void)appendLog:(NSString *)line {
    dispatch_async(dispatch_get_main_queue(), ^{
        NSDateFormatter *df = [[NSDateFormatter alloc] init]; df.dateFormat = @"HH:mm:ss";
        NSString *msg = [NSString stringWithFormat:@"[%@] %@\n", [df stringFromDate:[NSDate date]], line];
        NSAttributedString *as = [[NSAttributedString alloc] initWithString:msg attributes:@{
            NSFontAttributeName: [NSFont monospacedSystemFontOfSize:11.0 weight:NSFontWeightRegular],
            NSForegroundColorAttributeName: [NSColor labelColor],
        }];
        [self.logView.textStorage appendAttributedString:as];
        [self.logView scrollRangeToVisible:NSMakeRange(self.logView.string.length, 0)];
    });
}
- (void)refreshLocalStatus {
    NSString *wpaSha = sha256HexOfFile(@"/private/var/ngpu/bin/unixnu-wpa_supplicant");
    if ([wpaSha isEqualToString:kProtectedWpaSha256]) {
        self.wpaLabel.stringValue = @"wpa_supplicant: v21 已固化（受保护）";
        self.wpaLabel.textColor = [NSColor systemGreenColor];
    } else if (wpaSha.length) {
        self.wpaLabel.stringValue = [NSString stringWithFormat:@"wpa_supplicant: %@…（受保护）", [wpaSha substringToIndex:10]];
        self.wpaLabel.textColor = [NSColor systemOrangeColor];
    } else {
        self.wpaLabel.stringValue = @"wpa_supplicant: 未检测到";
        self.wpaLabel.textColor = [NSColor secondaryLabelColor];
    }
    NSString *stagedImg = [[stagingBaseDir() stringByAppendingPathComponent:@"boot-staging"] stringByAppendingPathComponent:@"boot-macos-opd2513.img"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:stagedImg]) {
        NSString *sha = sha256HexOfFile(stagedImg) ?: @"?";
        self.bootStagedLabel.stringValue = [NSString stringWithFormat:@"暂存镜像: %@…（待 to_macos.sh 同步）", [sha substringToIndex:MIN((NSUInteger)12, sha.length)]];
        self.bootStagedLabel.textColor = [NSColor systemBlueColor];
    } else {
        self.bootStagedLabel.stringValue = @"暂存镜像: 无（绝不直刷分区）";
        self.bootStagedLabel.textColor = [NSColor secondaryLabelColor];
    }
}

- (void)applicationDidFinishLaunching:(NSNotification *)n {
    (void)n;
    NSRect fr = NSMakeRect(0, 0, 860, 640);
    self.window = [[NSWindow alloc] initWithContentRect:fr
        styleMask:(NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable|NSWindowStyleMaskFullSizeContentView)
        backing:NSBackingStoreBuffered defer:NO];
    self.window.title = @"UniXNU 更新器";
    self.window.titlebarAppearsTransparent = YES;
    self.window.titleVisibility = NSWindowTitleHidden;
    self.window.movableByWindowBackground = YES;
    self.window.delegate = self;
    [self.window center];

    NSVisualEffectView *bg = [[NSVisualEffectView alloc] initWithFrame:fr];
    bg.material = NSVisualEffectMaterialHUDWindow;
    bg.blendingMode = NSVisualEffectBlendingModeBehindWindow;
    bg.state = NSVisualEffectStateActive;
    self.window.contentView = bg;

    [bg addSubview:[self makeLbl:@"UniXNU 更新器" f:NSMakeRect(28, 586, 300, 28) sz:20 b:YES c:nil]];
    [bg addSubview:[self makeLbl:@"OnePlus Pad 3 Pro (OPD2513) · GitHub HTTPS" f:NSMakeRect(28, 566, 380, 18) sz:12 b:NO c:[NSColor secondaryLabelColor]]];
    NSView *badge = [[NSView alloc] initWithFrame:NSMakeRect(660, 578, 172, 26)];
    badge.wantsLayer = YES; badge.layer.cornerRadius = 13;
    badge.layer.backgroundColor = [[NSColor systemGreenColor] colorWithAlphaComponent:0.18].CGColor;
    badge.layer.borderWidth = 1.0; badge.layer.borderColor = [[NSColor systemGreenColor] colorWithAlphaComponent:0.55].CGColor;
    NSTextField *bl = [self makeLbl:@"安全模式 · 不直刷分区" f:NSMakeRect(10, 4, 152, 18) sz:11 b:YES c:[NSColor systemGreenColor]];
    bl.alignment = NSTextAlignmentCenter; [badge addSubview:bl]; [bg addSubview:badge];
    NSView *c1 = makeCard(NSMakeRect(24, 476, 812, 80), 12); [bg addSubview:c1];
    [c1 addSubview:[self makeLbl:@"仓库" f:NSMakeRect(16, 46, 44, 20) sz:12 b:YES c:nil]];
    NSString *savedRepo = [[NSUserDefaults standardUserDefaults] stringForKey:kRepoDefaultsKey];
    self.repoField = [[NSTextField alloc] initWithFrame:NSMakeRect(62, 44, 490, 24)];
    self.repoField.stringValue = savedRepo.length ? savedRepo : kDefaultRepo;
    [c1 addSubview:self.repoField];
    self.checkBtn = [self makeBtn:@"检查更新" f:NSMakeRect(564, 42, 110, 28) a:@selector(checkUpdates:)];
    [c1 addSubview:self.checkBtn];
    [c1 addSubview:[self makeBtn:@"打开暂存目录" f:NSMakeRect(682, 42, 114, 28) a:@selector(openStagingDir:)]];
    [c1 addSubview:[self makeLbl:@"PAT" f:NSMakeRect(16, 12, 44, 20) sz:12 b:YES c:nil]];
    self.patField = [[NSSecureTextField alloc] initWithFrame:NSMakeRect(62, 10, 490, 24)];
    self.patField.placeholderString = loadGitHubPAT().length ? @"已安全保存在 Keychain（可覆盖）" : @"Fine-Grained PAT（存 Keychain）";
    [c1 addSubview:self.patField];
    [c1 addSubview:[self makeBtn:@"保存 PAT" f:NSMakeRect(564, 8, 110, 28) a:@selector(savePat:)]];
    [c1 addSubview:[self makeBtn:@"清除 PAT" f:NSMakeRect(682, 8, 114, 28) a:@selector(clearPat:)]];

    NSView *c2 = makeCard(NSMakeRect(24, 198, 392, 266), 12); [bg addSubview:c2];
    [c2 addSubview:[self makeLbl:@"状态与操作" f:NSMakeRect(16, 232, 200, 20) sz:13 b:YES c:nil]];
    self.statusLabel = [self makeLbl:@"状态: 就绪" f:NSMakeRect(16, 202, 360, 18) sz:12 b:NO c:nil];
    self.remoteLabel = [self makeLbl:@"远端: 尚未检查" f:NSMakeRect(16, 178, 360, 18) sz:12 b:NO c:[NSColor secondaryLabelColor]];
    self.wpaLabel = [self makeLbl:@"wpa_supplicant: 检查中…" f:NSMakeRect(16, 154, 360, 18) sz:12 b:NO c:[NSColor secondaryLabelColor]];
    self.bootStagedLabel = [self makeLbl:@"暂存镜像: 检查中…" f:NSMakeRect(16, 130, 360, 18) sz:12 b:NO c:[NSColor secondaryLabelColor]];
    self.artifactLabel = [self makeLbl:@"云构建: 尚未查询" f:NSMakeRect(16, 106, 360, 18) sz:12 b:NO c:[NSColor secondaryLabelColor]];
    [c2 addSubview:self.statusLabel]; [c2 addSubview:self.remoteLabel];
    [c2 addSubview:self.wpaLabel]; [c2 addSubview:self.bootStagedLabel]; [c2 addSubview:self.artifactLabel];
    self.stageBootBtn = [self makeBtn:@"下载 96 MiB AVB" f:NSMakeRect(16, 56, 174, 30) a:@selector(stageBootImage:)];
    self.stageBootBtn.enabled = NO;
    self.dispatchBtn = [self makeBtn:@"触发云构建" f:NSMakeRect(200, 56, 174, 30) a:@selector(dispatchCloudBuild:)];
    self.listArtifactsBtn = [self makeBtn:@"查询 Artifacts" f:NSMakeRect(16, 18, 174, 30) a:@selector(checkArtifacts:)];
    self.dlArtifactBtn = [self makeBtn:@"下载最新 Artifact" f:NSMakeRect(200, 18, 174, 30) a:@selector(downloadArtifact:)];
    self.dlArtifactBtn.enabled = NO;
    [c2 addSubview:self.stageBootBtn]; [c2 addSubview:self.dispatchBtn];
    [c2 addSubview:self.listArtifactsBtn]; [c2 addSubview:self.dlArtifactBtn];
    NSView *c3 = makeCard(NSMakeRect(428, 198, 408, 266), 12); [bg addSubview:c3];
    [c3 addSubview:[self makeLbl:@"更新日志" f:NSMakeRect(16, 232, 160, 20) sz:13 b:YES c:nil]];
    self.changelogMetaLabel = [self makeLbl:@"加载中…" f:NSMakeRect(220, 233, 172, 18) sz:11 b:NO c:[NSColor secondaryLabelColor]];
    self.changelogMetaLabel.alignment = NSTextAlignmentRight;
    [c3 addSubview:self.changelogMetaLabel];
    NSScrollView *csv = [[NSScrollView alloc] initWithFrame:NSMakeRect(14, 14, 380, 210)];
    csv.hasVerticalScroller = YES; csv.drawsBackground = NO; csv.borderType = NSNoBorder;
    self.changelogView = [[NSTextView alloc] initWithFrame:NSMakeRect(0, 0, 366, 210)];
    self.changelogView.editable = NO; self.changelogView.selectable = YES;
    self.changelogView.drawsBackground = NO;
    csv.documentView = self.changelogView;
    [c3 addSubview:csv];

    NSView *c4 = makeCard(NSMakeRect(24, 22, 812, 164), 12); [bg addSubview:c4];
    [c4 addSubview:[self makeLbl:@"白名单回滚" f:NSMakeRect(16, 128, 90, 20) sz:12 b:YES c:nil]];
    NSArray<NSString *> *apps = whitelistedApps();
    for (NSUInteger i = 0; i < apps.count; i++) {
        NSButton *rb = [self makeBtn:[NSString stringWithFormat:@"回滚 %@", apps[i]] f:NSMakeRect(108 + i * 232, 124, 222, 26) a:@selector(rollbackApp:)];
        rb.tag = (NSInteger)i; [c4 addSubview:rb];
    }
    NSScrollView *lsv = [[NSScrollView alloc] initWithFrame:NSMakeRect(14, 12, 784, 102)];
    lsv.hasVerticalScroller = YES; lsv.drawsBackground = NO; lsv.borderType = NSNoBorder;
    self.logView = [[NSTextView alloc] initWithFrame:NSMakeRect(0, 0, 770, 102)];
    self.logView.editable = NO; self.logView.selectable = YES;
    self.logView.drawsBackground = NO;
    lsv.documentView = self.logView;
    [c4 addSubview:lsv];

    [self refreshLocalStatus];
    [self appendLog:@"已启用安全暂存模式：仅写入 ~/Library/Application Support/PadUpdater/。"];
    [self appendLog:@"保护策略：跳过 NativeMetal 与 v21 unixnu-wpa_supplicant。"];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
    [self checkUpdates:nil];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { (void)sender; return YES; }
- (NSString *)validatedRepo {
    NSString *raw = [self.repoField.stringValue stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    NSArray<NSString *> *parts = [raw componentsSeparatedByString:@"/"];
    if (parts.count != 2 || parts[0].length == 0 || parts[1].length == 0) return nil;
    NSCharacterSet *allowed = [NSCharacterSet characterSetWithCharactersInString:@"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"];
    if ([[parts[0] stringByTrimmingCharactersInSet:allowed] length] != 0) return nil;
    if ([[parts[1] stringByTrimmingCharactersInSet:allowed] length] != 0) return nil;
    return raw;
}

- (NSMutableURLRequest *)githubRequest:(NSString *)urlStr {
    NSURL *url = [NSURL URLWithString:urlStr];
    if (!url || ![url.scheme.lowercaseString isEqualToString:@"https"]) return nil;
    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:20.0];
    [req setValue:@"PadUpdater/1.1 (OPD2513)" forHTTPHeaderField:@"User-Agent"];
    [req setValue:@"application/vnd.github+json" forHTTPHeaderField:@"Accept"];
    if ([url.host.lowercaseString isEqualToString:@"api.github.com"]) {
        NSString *pat = loadGitHubPAT();
        if (pat.length) [req setValue:[NSString stringWithFormat:@"Bearer %@", pat] forHTTPHeaderField:@"Authorization"];
    }
    return req;
}

- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task willPerformHTTPRedirection:(NSHTTPURLResponse *)response newRequest:(NSURLRequest *)request completionHandler:(void (^)(NSURLRequest *))completionHandler {
    (void)session; (void)task; (void)response;
    NSMutableURLRequest *mr = [request mutableCopy];
    if (![mr.URL.host.lowercaseString isEqualToString:@"api.github.com"]) [mr setValue:nil forHTTPHeaderField:@"Authorization"];
    completionHandler(mr);
}
- (void)renderChangelogWithTag:(NSString *)tag body:(NSString *)body commits:(NSArray *)commits zhChangelog:(NSString *)zhChangelog {
    NSMutableAttributedString *out = [[NSMutableAttributedString alloc] init];
    NSDictionary *hdrA = @{ NSFontAttributeName:[NSFont boldSystemFontOfSize:12], NSForegroundColorAttributeName:[NSColor systemCyanColor] };
    NSDictionary *dtA  = @{ NSFontAttributeName:[NSFont monospacedSystemFontOfSize:10.5 weight:NSFontWeightRegular], NSForegroundColorAttributeName:[NSColor secondaryLabelColor] };
    NSDictionary *msgA = @{ NSFontAttributeName:[NSFont systemFontOfSize:12], NSForegroundColorAttributeName:[NSColor labelColor] };
    if (tag.length) {
        [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"★ 最新 Release: %@\n", tag] attributes:hdrA]];
        if (body.length) {
            NSString *trim = body.length > 260 ? [[body substringToIndex:260] stringByAppendingString:@"…"] : body;
            [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@\n\n", trim] attributes:dtA]];
        }
    }
    NSUInteger zhCount = 0;
    if (zhChangelog.length) {
        NSArray<NSString *> *lines = [zhChangelog componentsSeparatedByCharactersInSet:[NSCharacterSet newlineCharacterSet]];
        for (NSString *raw in lines) {
            NSString *line = [raw stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
            if (!line.length || [line hasPrefix:@"#"]) continue;
            if ([line hasPrefix:@"- "]) {
                NSString *entry = [line substringFromIndex:2];
                NSArray<NSString *> *parts = [entry componentsSeparatedByString:@" | "];
                if (parts.count >= 3) {
                    NSString *dt = parts[1];
                    NSString *msg = [[parts subarrayWithRange:NSMakeRange(2, parts.count - 2)] componentsJoinedByString:@" | "];
                    [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@  ", dt] attributes:dtA]];
                    [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@\n", msg] attributes:msgA]];
                    zhCount++;
                    continue;
                }
                [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"• %@\n", entry] attributes:msgA]];
                zhCount++;
            } else {
                [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@\n", line] attributes:dtA]];
            }
        }
    }
    if (zhCount == 0) {
        NSISO8601DateFormatter *iso = [[NSISO8601DateFormatter alloc] init];
        NSDateFormatter *localFmt = [[NSDateFormatter alloc] init];
        localFmt.timeZone = [NSTimeZone localTimeZone];
        localFmt.dateFormat = @"MM-dd HH:mm";
        for (NSDictionary *c in commits) {
            NSString *date = [c[@"commit"][@"author"][@"date"] isKindOfClass:[NSString class]] ? c[@"commit"][@"author"][@"date"] : @"";
            NSDate *parsed = date.length ? [iso dateFromString:date] : nil;
            NSString *shortDt = parsed ? [localFmt stringFromDate:parsed] : @"";
            if (!shortDt.length && date.length >= 16) {
                shortDt = [[date substringWithRange:NSMakeRange(5, 11)] stringByReplacingOccurrencesOfString:@"T" withString:@" "];
            }
            NSString *rawMsg = [c[@"commit"][@"message"] isKindOfClass:[NSString class]] ? c[@"commit"][@"message"] : @"";
            NSString *first = [[rawMsg componentsSeparatedByString:@"\n"] firstObject] ?: @"";
            [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@  ", shortDt] attributes:dtA]];
            [out appendAttributedString:[[NSAttributedString alloc] initWithString:[NSString stringWithFormat:@"%@\n", first] attributes:msgA]];
        }
    }
    if (!out.length) [out appendAttributedString:[[NSAttributedString alloc] initWithString:@"暂无可显示的更新日志。" attributes:dtA]];
    [self.changelogView.textStorage setAttributedString:out];
    self.changelogMetaLabel.stringValue = zhCount > 0
        ? [NSString stringWithFormat:@"中文日志 · %lu 条", (unsigned long)zhCount]
        : [NSString stringWithFormat:@"最近 %lu 条提交", (unsigned long)commits.count];
}
- (void)checkUpdates:(id)sender {
    (void)sender;
    NSString *repo = [self validatedRepo];
    if (!repo) { [self appendLog:@"仓库格式必须为 owner/repo。"]; return; }
    [[NSUserDefaults standardUserDefaults] setObject:repo forKey:kRepoDefaultsKey];
    self.checkBtn.enabled = NO; self.stageBootBtn.enabled = NO;
    self.pendingBootURL = nil; self.pendingBootSha256 = nil; self.pendingBootName = nil;
    self.statusLabel.stringValue = @"状态: 正在查询 GitHub…";
    self.changelogMetaLabel.stringValue = @"拉取中…";
    NSString *commitsURL = [NSString stringWithFormat:@"https://api.github.com/repos/%@/commits?sha=main&per_page=8", repo];
    [[[NSURLSession sharedSession] dataTaskWithRequest:[self githubRequest:commitsURL] completionHandler:^(NSData *cd, NSURLResponse *cr, NSError *ce) {
        NSHTTPURLResponse *chr = (NSHTTPURLResponse *)cr;
        NSArray *commits = @[];
        NSString *topInfo = [NSString stringWithFormat:@"commits HTTP %ld", (long)chr.statusCode];
        if (!ce && chr.statusCode == 200 && cd) {
            id j = [NSJSONSerialization JSONObjectWithData:cd options:0 error:nil];
            if ([j isKindOfClass:[NSArray class]]) {
                commits = (NSArray *)j;
                NSString *sha = [commits.firstObject[@"sha"] isKindOfClass:[NSString class]] ? commits.firstObject[@"sha"] : @"";
                if (sha.length >= 7) topInfo = [NSString stringWithFormat:@"main @ %@", [sha substringToIndex:7]];
            }
        }
        [self fetchChineseChangelogForRepo:repo commits:commits topInfo:topInfo];
    }] resume];
}
- (void)fetchChineseChangelogForRepo:(NSString *)repo commits:(NSArray *)commits topInfo:(NSString *)topInfo {
    NSString *zhURL = [NSString stringWithFormat:@"https://api.github.com/repos/%@/contents/CHANGELOG.zh-CN.md?ref=main", repo];
    NSMutableURLRequest *req = [self githubRequest:zhURL];
    [req setValue:@"application/vnd.github.raw+json" forHTTPHeaderField:@"Accept"];
    [[[NSURLSession sharedSession] dataTaskWithRequest:req completionHandler:^(NSData *zd, NSURLResponse *zr, NSError *ze) {
        NSHTTPURLResponse *zhr = (NSHTTPURLResponse *)zr;
        NSString *zhText = nil;
        if (!ze && zhr.statusCode == 200 && zd.length) {
            zhText = [[NSString alloc] initWithData:zd encoding:NSUTF8StringEncoding];
        }
        [self fetchReleaseForRepo:repo commits:commits topInfo:topInfo zhChangelog:zhText];
    }] resume];
}
- (void)fetchReleaseForRepo:(NSString *)repo commits:(NSArray *)commits topInfo:(NSString *)topInfo zhChangelog:(NSString *)zhChangelog {
    NSString *relURL = [NSString stringWithFormat:@"https://api.github.com/repos/%@/releases/latest", repo];
    [[[NSURLSession sharedSession] dataTaskWithRequest:[self githubRequest:relURL] completionHandler:^(NSData *rd, NSURLResponse *rr, NSError *re) {
        NSHTTPURLResponse *rhr = (NSHTTPURLResponse *)rr;
        NSString *tag = nil, *body = nil, *bootURL = nil, *bootName = nil, *bootSha = nil;
        if (!re && rhr.statusCode == 200 && rd) {
            NSDictionary *j = [NSJSONSerialization JSONObjectWithData:rd options:0 error:nil];
            if ([j isKindOfClass:[NSDictionary class]]) {
                tag = [j[@"tag_name"] isKindOfClass:[NSString class]] ? j[@"tag_name"] : nil;
                body = [j[@"body"] isKindOfClass:[NSString class]] ? j[@"body"] : nil;
                NSArray *assets = [j[@"assets"] isKindOfClass:[NSArray class]] ? j[@"assets"] : @[];
                for (NSDictionary *a in assets) {
                    NSString *nm = [a[@"name"] isKindOfClass:[NSString class]] ? a[@"name"] : @"";
                    NSString *dg = [a[@"digest"] isKindOfClass:[NSString class]] ? a[@"digest"] : @"";
                    if ([nm hasSuffix:@".img"] && [a[@"browser_download_url"] isKindOfClass:[NSString class]]) {
                        bootName = nm;
                        bootURL = a[@"browser_download_url"];
                        if ([dg hasPrefix:@"sha256:"]) bootSha = [dg substringFromIndex:7];
                    }
                }
            }
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            self.checkBtn.enabled = YES;
            self.pendingBootURL = bootURL;
            self.pendingBootName = bootName;
            self.pendingBootSha256 = isValidSha256Hex(bootSha) ? bootSha : nil;
            self.stageBootBtn.enabled = (bootURL.length > 0);
            [self renderChangelogWithTag:tag body:body commits:commits zhChangelog:zhChangelog];
            if (tag.length) {
                self.remoteLabel.stringValue = [NSString stringWithFormat:@"远端: %@ · %@", topInfo, tag];
                self.statusLabel.stringValue = bootURL.length ? @"状态: 发现可暂存 96 MiB 镜像" : @"状态: 已拉取更新日志";
            } else {
                self.remoteLabel.stringValue = [NSString stringWithFormat:@"远端: %@（无 Release）", topInfo];
                self.statusLabel.stringValue = @"状态: 已拉取更新日志";
            }
            [self appendLog:[NSString stringWithFormat:@"检查完成: %@，%lu 条提交%@%@", topInfo, (unsigned long)commits.count, zhChangelog.length ? @"（已加载中文日志）" : @"", tag.length ? [NSString stringWithFormat:@"，Release %@", tag] : @""]];
            [self refreshLocalStatus];
        });
    }] resume];
}
- (void)openStagingDir:(id)sender {
    (void)sender;
    NSString *dir = stagingBaseDir();
    ensurePrivateDir([dir stringByAppendingPathComponent:@"boot-staging"]);
    ensurePrivateDir([dir stringByAppendingPathComponent:@"artifacts"]);
    [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:dir]];
}

- (void)savePat:(id)sender {
    (void)sender;
    NSString *pat = [self.patField.stringValue stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (!pat.length) { [self appendLog:@"PAT 为空，未修改 Keychain。"]; return; }
    if (saveGitHubPAT(pat)) {
        self.patField.stringValue = @"";
        self.patField.placeholderString = @"已安全保存在 Keychain（可覆盖）";
        [self appendLog:@"Fine-Grained PAT 已保存至 macOS Keychain。"];
    } else {
        [self appendLog:@"保存 PAT 至 Keychain 失败。"];
    }
}

- (void)clearPat:(id)sender {
    (void)sender;
    saveGitHubPAT(@"");
    self.patField.stringValue = @"";
    self.patField.placeholderString = @"Fine-Grained PAT（存 Keychain）";
    [self appendLog:@"已从 Keychain 清除 PAT。"];
}

- (void)dispatchCloudBuild:(id)sender {
    (void)sender;
    NSString *repo = [self validatedRepo];
    if (!repo) { [self appendLog:@"仓库格式必须为 owner/repo。"]; return; }
    if (!loadGitHubPAT().length) {
        [self appendLog:@"请先填写并保存 Fine-Grained PAT（需 actions:write）。"];
        return;
    }
    self.dispatchBtn.enabled = NO;
    self.artifactLabel.stringValue = @"云构建: 正在触发…";
    NSString *u = [NSString stringWithFormat:@"https://api.github.com/repos/%@/actions/workflows/cloud-build.yml/dispatches", repo];
    NSMutableURLRequest *req = [self githubRequest:u];
    req.HTTPMethod = @"POST";
    [req setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    req.HTTPBody = [NSJSONSerialization dataWithJSONObject:@{@"ref":@"main",@"inputs":@{@"target":@"apps"}} options:0 error:nil];
    [[[NSURLSession sharedSession] dataTaskWithRequest:req completionHandler:^(NSData *d, NSURLResponse *r, NSError *e) {
        (void)d;
        NSHTTPURLResponse *hr = (NSHTTPURLResponse *)r;
        dispatch_async(dispatch_get_main_queue(), ^{
            self.dispatchBtn.enabled = YES;
            if (!e && hr.statusCode == 204) {
                self.artifactLabel.stringValue = @"云构建: 已触发，等待 runner 完成";
                [self appendLog:@"已触发 cloud-build.yml (target=apps)。"];
            } else {
                self.artifactLabel.stringValue = [NSString stringWithFormat:@"云构建: 触发失败 HTTP %ld", (long)hr.statusCode];
                [self appendLog:[NSString stringWithFormat:@"触发云构建失败: HTTP %ld %@", (long)hr.statusCode, e.localizedDescription ?: @""]];
            }
        });
    }] resume];
}
- (void)checkArtifacts:(id)sender {
    (void)sender;
    NSString *repo = [self validatedRepo];
    if (!repo) { [self appendLog:@"仓库格式必须为 owner/repo。"]; return; }
    self.listArtifactsBtn.enabled = NO;
    self.dlArtifactBtn.enabled = NO;
    self.pendingArtifactURL = nil;
    self.pendingArtifactName = nil;
    self.artifactLabel.stringValue = @"云构建: 查询 Artifacts…";
    NSString *u = [NSString stringWithFormat:@"https://api.github.com/repos/%@/actions/artifacts?per_page=10", repo];
    [[[NSURLSession sharedSession] dataTaskWithRequest:[self githubRequest:u] completionHandler:^(NSData *d, NSURLResponse *r, NSError *e) {
        NSHTTPURLResponse *hr = (NSHTTPURLResponse *)r;
        NSString *foundURL = nil, *foundName = nil, *created = nil;
        unsigned long long sz = 0;
        if (!e && hr.statusCode == 200 && d) {
            NSDictionary *j = [NSJSONSerialization JSONObjectWithData:d options:0 error:nil];
            NSArray *arts = [j[@"artifacts"] isKindOfClass:[NSArray class]] ? j[@"artifacts"] : @[];
            for (NSDictionary *a in arts) {
                if ([a[@"expired"] boolValue]) continue;
                NSString *nm = [a[@"name"] isKindOfClass:[NSString class]] ? a[@"name"] : @"";
                NSString *dl = [a[@"archive_download_url"] isKindOfClass:[NSString class]] ? a[@"archive_download_url"] : @"";
                if (dl.length) {
                    foundName = nm; foundURL = dl;
                    created = [a[@"created_at"] isKindOfClass:[NSString class]] ? a[@"created_at"] : @"";
                    sz = [a[@"size_in_bytes"] unsignedLongLongValue];
                    break;
                }
            }
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            self.listArtifactsBtn.enabled = YES;
            if (foundURL.length) {
                self.pendingArtifactURL = foundURL;
                self.pendingArtifactName = foundName;
                self.dlArtifactBtn.enabled = YES;
                self.artifactLabel.stringValue = [NSString stringWithFormat:@"云构建: %@ (%.2f MB)", foundName, sz / 1048576.0];
                [self appendLog:[NSString stringWithFormat:@"发现可用 Artifact: %@ (%llu B, %@)", foundName, sz, created]];
            } else if (!e && hr.statusCode == 200) {
                self.artifactLabel.stringValue = @"云构建: 暂无未过期 Artifact";
                [self appendLog:@"未找到未过期的 Actions Artifact。"];
            } else {
                self.artifactLabel.stringValue = [NSString stringWithFormat:@"云构建: 查询失败 HTTP %ld", (long)hr.statusCode];
                [self appendLog:[NSString stringWithFormat:@"查询 Artifacts 失败: HTTP %ld %@", (long)hr.statusCode, e.localizedDescription ?: @""]];
            }
        });
    }] resume];
}
- (void)downloadArtifact:(id)sender {
    (void)sender;
    if (!self.pendingArtifactURL.length) return;
    if (!loadGitHubPAT().length) {
        [self appendLog:@"下载 Actions Artifact 需要先保存 PAT（actions:read）。"];
        return;
    }
    NSString *urlStr = self.pendingArtifactURL;
    NSString *name = self.pendingArtifactName.length ? self.pendingArtifactName : @"artifact";
    self.dlArtifactBtn.enabled = NO;
    self.artifactLabel.stringValue = @"云构建: 正在下载 Artifact…";
    NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
    NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg delegate:self delegateQueue:nil];
    [[sess downloadTaskWithRequest:[self githubRequest:urlStr] completionHandler:^(NSURL *loc, NSURLResponse *r, NSError *e) {
        NSHTTPURLResponse *hr = (NSHTTPURLResponse *)r;
        NSString *errMsg = nil, *destPath = nil, *sha = nil;
        if (e || hr.statusCode != 200 || !loc) {
            errMsg = [NSString stringWithFormat:@"下载失败: HTTP %ld %@", (long)hr.statusCode, e.localizedDescription ?: @""];
        } else {
            NSString *dir = [stagingBaseDir() stringByAppendingPathComponent:@"artifacts"];
            ensurePrivateDir(dir);
            destPath = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@.zip", name]];
            NSFileManager *fm = [NSFileManager defaultManager];
            if ([fm fileExistsAtPath:destPath]) [fm removeItemAtPath:destPath error:nil];
            NSError *mvErr = nil;
            if (![fm moveItemAtURL:loc toURL:[NSURL fileURLWithPath:destPath] error:&mvErr]) {
                errMsg = [NSString stringWithFormat:@"移动 Artifact 失败: %@", mvErr.localizedDescription ?: @""];
            } else {
                sha = sha256HexOfFile(destPath);
                [sha writeToFile:[destPath stringByAppendingString:@".sha256"] atomically:YES encoding:NSUTF8StringEncoding error:nil];
            }
        }
        [sess finishTasksAndInvalidate];
        dispatch_async(dispatch_get_main_queue(), ^{
            self.dlArtifactBtn.enabled = YES;
            if (errMsg) {
                self.artifactLabel.stringValue = @"云构建: Artifact 下载失败";
                [self appendLog:errMsg];
            } else {
                self.artifactLabel.stringValue = [NSString stringWithFormat:@"云构建: 已暂存 %@.zip", name];
                [self appendLog:[NSString stringWithFormat:@"已下载并暂存 Artifact: %@ (SHA256 %@…)", destPath.lastPathComponent, [sha substringToIndex:MIN((NSUInteger)12, sha.length)]]];
            }
        });
    }] resume];
}
- (void)stageBootImage:(id)sender {
    (void)sender;
    if (!self.pendingBootURL.length) return;
    NSString *urlStr = self.pendingBootURL;
    NSString *expectedSha = self.pendingBootSha256;
    self.stageBootBtn.enabled = NO;
    self.statusLabel.stringValue = @"状态: 正在下载并校验 96 MiB AVB…";
    NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
    NSURLSession *sess = [NSURLSession sessionWithConfiguration:cfg delegate:self delegateQueue:nil];
    [[sess downloadTaskWithRequest:[self githubRequest:urlStr] completionHandler:^(NSURL *loc, NSURLResponse *r, NSError *e) {
        NSHTTPURLResponse *hr = (NSHTTPURLResponse *)r;
        NSString *errMsg = nil, *actualSha = nil;
        if (e || hr.statusCode != 200 || !loc) {
            errMsg = [NSString stringWithFormat:@"下载镜像失败: HTTP %ld %@", (long)hr.statusCode, e.localizedDescription ?: @""];
        } else {
            NSString *reason = nil;
            if (!isValidBootImage(loc.path, &reason)) {
                errMsg = [NSString stringWithFormat:@"镜像校验拒绝: %@", reason ?: @"无效 AVB 镜像"];
            } else {
                actualSha = sha256HexOfFile(loc.path);
                if (expectedSha.length && ![actualSha.lowercaseString isEqualToString:expectedSha.lowercaseString]) {
                    errMsg = @"SHA-256 与 Release 摘要不一致，已丢弃。";
                } else {
                    NSString *dir = [stagingBaseDir() stringByAppendingPathComponent:@"boot-staging"];
                    ensurePrivateDir(dir);
                    NSString *dest = [dir stringByAppendingPathComponent:@"boot-macos-opd2513.img"];
                    NSString *prev = [dest stringByAppendingString:@".prev"];
                    NSFileManager *fm = [NSFileManager defaultManager];
                    if ([fm fileExistsAtPath:dest]) {
                        [fm removeItemAtPath:prev error:nil];
                        [fm moveItemAtPath:dest toPath:prev error:nil];
                    }
                    NSError *mvErr = nil;
                    if (![fm moveItemAtURL:loc toURL:[NSURL fileURLWithPath:dest] error:&mvErr]) {
                        errMsg = [NSString stringWithFormat:@"暂存失败: %@", mvErr.localizedDescription ?: @""];
                    } else {
                        [actualSha writeToFile:[dest stringByAppendingString:@".sha256"] atomically:YES encoding:NSUTF8StringEncoding error:nil];
                    }
                }
            }
        }
        [sess finishTasksAndInvalidate];
        dispatch_async(dispatch_get_main_queue(), ^{
            self.stageBootBtn.enabled = (self.pendingBootURL.length > 0);
            if (errMsg) {
                self.statusLabel.stringValue = @"状态: 镜像校验/暂存失败";
                [self appendLog:errMsg];
            } else {
                self.statusLabel.stringValue = @"状态: 已安全暂存 96 MiB AVB";
                [self appendLog:[NSString stringWithFormat:@"已暂存至 boot-staging/boot-macos-opd2513.img (SHA256 %@…)", [actualSha substringToIndex:MIN((NSUInteger)12, actualSha.length)]]];
            }
            [self refreshLocalStatus];
        });
    }] resume];
}
- (void)rollbackApp:(id)sender {
    NSButton *b = (NSButton *)sender;
    NSArray<NSString *> *apps = whitelistedApps();
    if (b.tag < 0 || (NSUInteger)b.tag >= apps.count) return;
    NSString *appName = apps[(NSUInteger)b.tag];
    NSString *appPath = [@"/Applications" stringByAppendingPathComponent:appName];
    NSString *prevPath = [appPath stringByAppendingString:@".prev"];
    NSFileManager *fm = [NSFileManager defaultManager];
    if (![fm fileExistsAtPath:prevPath]) {
        [self appendLog:[NSString stringWithFormat:@"未找到回滚备份: %@.prev", appName]];
        return;
    }
    NSDictionary *plist = [NSDictionary dictionaryWithContentsOfFile:[prevPath stringByAppendingPathComponent:@"Contents/Info.plist"]];
    id rawExe = plist[@"CFBundleExecutable"];
    NSString *exeName = [rawExe isKindOfClass:[NSString class]] ? (NSString *)rawExe : nil;
    NSString *exePath = exeName.length ? [prevPath stringByAppendingPathComponent:[NSString stringWithFormat:@"Contents/MacOS/%@", exeName]] : nil;
    if (!exePath || !isValidArm64MachO(exePath)) {
        [self appendLog:[NSString stringWithFormat:@"回滚拒绝: %@.prev 不是有效 ARM64 Mach-O。", appName]];
        return;
    }
    NSString *tmpPath = [appPath stringByAppendingString:@".rollback-tmp"];
    [fm removeItemAtPath:tmpPath error:nil];
    NSError *err = nil;
    if ([fm fileExistsAtPath:appPath] && ![fm moveItemAtPath:appPath toPath:tmpPath error:&err]) {
        [self appendLog:[NSString stringWithFormat:@"回滚失败(暂移当前版本): %@", err.localizedDescription ?: @""]];
        return;
    }
    if (![fm moveItemAtPath:prevPath toPath:appPath error:&err]) {
        if ([fm fileExistsAtPath:tmpPath]) [fm moveItemAtPath:tmpPath toPath:appPath error:nil];
        [self appendLog:[NSString stringWithFormat:@"回滚失败(恢复备份): %@", err.localizedDescription ?: @""]];
        return;
    }
    if ([fm fileExistsAtPath:tmpPath]) [fm moveItemAtPath:tmpPath toPath:prevPath error:nil];
    [self appendLog:[NSString stringWithFormat:@"已安全回滚 %@（旧版已互换为 .prev）。", appName]];
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        (void)argc; (void)argv;
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        AppDelegate *delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}