// Test-only declarations for the private CoreGraphics virtual display API.
#import <Cocoa/Cocoa.h>

@interface CGVirtualDisplayDescriptor : NSObject
@property(nonatomic, strong) dispatch_queue_t queue;
@property(nonatomic, copy) NSString *name;
@property(nonatomic) unsigned int maxPixelsWide, maxPixelsHigh, vendorID, productID, serialNum;
@property(nonatomic) CGSize sizeInMillimeters;
@end
@interface CGVirtualDisplayMode : NSObject
- (instancetype)initWithWidth:(unsigned int)width height:(unsigned int)height refreshRate:(double)rate;
@end
@interface CGVirtualDisplaySettings : NSObject
@property(nonatomic, strong) NSArray *modes;
@end
@interface CGVirtualDisplay : NSObject
- (instancetype)initWithDescriptor:(CGVirtualDisplayDescriptor *)descriptor;
- (BOOL)applySettings:(CGVirtualDisplaySettings *)settings;
@property(nonatomic, readonly) CGDirectDisplayID displayID;
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc < 2)
            return 2;
        NSMutableArray *displays = [NSMutableArray array];
        for (int i = 0; i < 2; ++i) {
            CGVirtualDisplayDescriptor *d = [CGVirtualDisplayDescriptor new];
            d.queue = dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0);
            d.vendorID = 0x534c;
            d.productID = 1;
            d.serialNum = i + 1;
            d.name = [NSString stringWithFormat:@"Solin Test %d", i + 1];
            d.sizeInMillimeters = CGSizeMake(480, 270);
            d.maxPixelsWide = i ? 1600 : 1280;
            d.maxPixelsHigh = i ? 900 : 720;
            CGVirtualDisplay *display = [[CGVirtualDisplay alloc] initWithDescriptor:d];
            CGVirtualDisplaySettings *settings = [CGVirtualDisplaySettings new];
            settings.modes = @[[[CGVirtualDisplayMode alloc] initWithWidth:d.maxPixelsWide
                height:d.maxPixelsHigh refreshRate:60]];
            if (![display applySettings:settings] || !display.displayID) {
                NSLog(@"Failed to create %@", d.name);
                return 1;
            }
            [displays addObject:display];
            NSLog(@"Created %@ (id %u)", d.name, display.displayID);
        }
        // The displays live exactly as long as their owner retains them.
        NSTask *task = [NSTask new];
        task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
        task.arguments = [NSProcessInfo.processInfo.arguments subarrayWithRange:NSMakeRange(1, argc - 1)];
        NSError *error = nil;
        if (![task launchAndReturnError:&error]) {
            NSLog(@"Could not launch display tests: %@", error);
            return 1;
        }
        [task waitUntilExit];
        [displays removeAllObjects];
        return task.terminationStatus;
    }
}
