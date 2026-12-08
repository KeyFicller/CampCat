#include "core/realtime/screen_capture_source.h"

#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>

#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstring>

namespace {

cv::Mat bgra_buffer_to_cropped_bgr(const void *_base, int _width, int _height,
                                   size_t _bytes_per_row, int _crop_top) {
    if (_base == nullptr || _width <= 0 || _height <= 0) {
        return {};
    }
    const int crop_y = std::clamp(_crop_top, 0, std::max(0, _height - 1));
    const int out_h = _height - crop_y;
    if (out_h <= 0) {
        return {};
    }
    const cv::Mat bgra(_height, _width, CV_8UC4, const_cast<void *>(_base),
                       _bytes_per_row);
    const cv::Mat roi = bgra(cv::Rect(0, crop_y, _width, out_h));
    cv::Mat bgr;
    cv::cvtColor(roi, bgr, cv::COLOR_BGRA2BGR);
    return bgr;
}

cv::Mat cgimage_to_cropped_bgr(CGImageRef _img, int _crop_top) {
    if (_img == nullptr) {
        return {};
    }
    const int w = static_cast<int>(CGImageGetWidth(_img));
    const int h = static_cast<int>(CGImageGetHeight(_img));
    if (w <= 0 || h <= 0) {
        return {};
    }
    cv::Mat bgra(h, w, CV_8UC4);
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        bgra.data, static_cast<size_t>(w), static_cast<size_t>(h), 8,
        static_cast<size_t>(bgra.step), cs,
        static_cast<uint32_t>(kCGBitmapByteOrder32Little) |
            static_cast<uint32_t>(kCGImageAlphaPremultipliedFirst));
    CGColorSpaceRelease(cs);
    if (ctx == nullptr) {
        return {};
    }
    CGContextDrawImage(ctx, CGRectMake(0, 0, w, h), _img);
    CGContextRelease(ctx);
    return bgra_buffer_to_cropped_bgr(bgra.data, w, h,
                                      static_cast<size_t>(bgra.step),
                                      _crop_top);
}

bool contains_case_insensitive(NSString *_haystack,
                               const std::string &_needle) {
    if (_needle.empty()) {
        return true;
    }
    if (_haystack == nil) {
        return false;
    }
    NSString *ns_needle = [NSString stringWithUTF8String:_needle.c_str()];
    if (ns_needle == nil) {
        return false;
    }
    return [_haystack localizedCaseInsensitiveContainsString:ns_needle];
}

} // namespace

@interface CampCatSCKOutput : NSObject <SCStreamOutput>
@property(nonatomic, assign) campcat::realtime::frame_queue *queue;
@property(nonatomic, assign) int cropTop;
@property(nonatomic, assign) std::atomic<uint64_t> *seqCounter;
@end

@implementation CampCatSCKOutput
- (void)stream:(SCStream *)stream
    didOutputSampleBuffer:(CMSampleBufferRef)sampleBuffer
                   ofType:(SCStreamOutputType)type {
    (void)stream;
    if (type != SCStreamOutputTypeScreen || self.queue == nullptr) {
        return;
    }
    if (!CMSampleBufferDataIsReady(sampleBuffer)) {
        return;
    }
    CVImageBufferRef pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer);
    if (pixelBuffer == nullptr) {
        return;
    }
    if (CVPixelBufferLockBaseAddress(pixelBuffer, kCVPixelBufferLock_ReadOnly) !=
        kCVReturnSuccess) {
        return;
    }
    const int w = static_cast<int>(CVPixelBufferGetWidth(pixelBuffer));
    const int h = static_cast<int>(CVPixelBufferGetHeight(pixelBuffer));
    const size_t stride = CVPixelBufferGetBytesPerRow(pixelBuffer);
    void *base = CVPixelBufferGetBaseAddress(pixelBuffer);
    cv::Mat bgr = bgra_buffer_to_cropped_bgr(base, w, h, stride, self.cropTop);
    CVPixelBufferUnlockBaseAddress(pixelBuffer, kCVPixelBufferLock_ReadOnly);

    if (bgr.empty()) {
        return;
    }
    campcat::realtime::captured_frame frame;
    frame.seq = self.seqCounter ? (++(*self.seqCounter)) : 0;
    frame.captured_at = std::chrono::steady_clock::now();
    frame.source_width = w;
    frame.source_height = h;
    frame.bgr = std::move(bgr);
    self.queue->push(std::move(frame));
}
@end

namespace campcat::realtime {

namespace {

class sck_capture_source final : public screen_capture_source {
public:
    explicit sck_capture_source(screen_capture_options _opts)
        : m_opts(std::move(_opts)) {}

    ~sck_capture_source() override { stop(); }

    bool start(frame_queue &_queue, std::string *_error_out) override {
        if (m_running.load()) {
            return true;
        }
        if (@available(macOS 12.3, *)) {
            // Ensure WindowServer/CGS connection is initialized even in CLI mode.
            [NSApplication sharedApplication];

            __block SCWindow *target = nil;
            __block NSString *err_msg = nil;
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);

            [SCShareableContent
                getShareableContentExcludingDesktopWindows:NO
                                       onScreenWindowsOnly:NO
                                         completionHandler:^(
                                             SCShareableContent *content,
                                             NSError *error) {
                                             if (error != nil) {
                                                 err_msg = [error localizedDescription];
                                             } else if (content != nil) {
                                                 for (SCWindow *w in content.windows) {
                                                     if (w.frame.size.height <= 100) {
                                                         continue;
                                                     }
                                                     NSString *app =
                                                         w.owningApplication.applicationName;
                                                     if (!contains_case_insensitive(
                                                             app, m_opts.app_name_substring)) {
                                                         continue;
                                                     }
                                                     if (!contains_case_insensitive(
                                                             w.title,
                                                             m_opts.window_title_substring)) {
                                                         continue;
                                                     }
                                                     target = w;
                                                     break;
                                                 }
                                             }
                                             dispatch_semaphore_signal(sem);
                                         }];

            dispatch_semaphore_wait(
                sem, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));

            if (err_msg != nil) {
                if (_error_out != nullptr) {
                    *_error_out = [err_msg UTF8String];
                }
                return false;
            }
            if (target == nil) {
                if (_error_out != nullptr) {
                    *_error_out =
                        "ScreenCaptureKit: matching window not found (app=\"" +
                        m_opts.app_name_substring + "\", title=\"" +
                        m_opts.window_title_substring + "\")";
                }
                return false;
            }

            SCContentFilter *filter =
                [[SCContentFilter alloc] initWithDesktopIndependentWindow:target];
            SCStreamConfiguration *cfg = [[SCStreamConfiguration alloc] init];
            const double scale = m_opts.scale_factor > 0.0 ? m_opts.scale_factor : 2.0;
            cfg.width = static_cast<size_t>(
                std::max(1.0, target.frame.size.width * scale));
            cfg.height = static_cast<size_t>(
                std::max(1.0, target.frame.size.height * scale));
            const int fps = std::clamp(m_opts.target_fps, 1, 120);
            cfg.minimumFrameInterval = CMTimeMake(1, fps);
            cfg.pixelFormat = kCVPixelFormatType_32BGRA;
            cfg.queueDepth = 3;

            // Push an initial static frame immediately so consumers don't wait
            // when the emulator screen is idle at startup.
            if (@available(macOS 14.0, *)) {
                dispatch_semaphore_t shot_sem = dispatch_semaphore_create(0);
                __block CGImageRef init_img = nullptr;
                [SCScreenshotManager
                    captureImageWithFilter:filter
                             configuration:cfg
                         completionHandler:^(CGImageRef img, NSError *err) {
                             (void)err;
                             if (img != nullptr) {
                                 init_img = CGImageRetain(img);
                             }
                             dispatch_semaphore_signal(shot_sem);
                         }];
                dispatch_semaphore_wait(
                    shot_sem,
                    dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC));
                if (init_img != nullptr) {
                    cv::Mat bgr =
                        cgimage_to_cropped_bgr(init_img, m_opts.titlebar_crop_px);
                    const int sw = static_cast<int>(CGImageGetWidth(init_img));
                    const int sh = static_cast<int>(CGImageGetHeight(init_img));
                    CGImageRelease(init_img);
                    if (!bgr.empty()) {
                        captured_frame f;
                        f.seq = ++m_seq;
                        f.captured_at = std::chrono::steady_clock::now();
                        f.source_width = sw;
                        f.source_height = sh;
                        f.bgr = std::move(bgr);
                        _queue.push(std::move(f));
                    }
                }
            }

            m_output = [[CampCatSCKOutput alloc] init];
            m_output.queue = &_queue;
            m_output.cropTop = m_opts.titlebar_crop_px;
            m_output.seqCounter = &m_seq;

            m_queue_dispatch =
                dispatch_queue_create("campcat.realtime.sck", DISPATCH_QUEUE_SERIAL);
            m_stream = [[SCStream alloc] initWithFilter:filter
                                          configuration:cfg
                                               delegate:nil];
            NSError *add_err = nil;
            if (![m_stream addStreamOutput:m_output
                                      type:SCStreamOutputTypeScreen
                        sampleHandlerQueue:m_queue_dispatch
                                     error:&add_err]) {
                if (_error_out != nullptr && add_err != nil) {
                    *_error_out = [[add_err localizedDescription] UTF8String];
                }
                m_stream = nil;
                m_output = nil;
                return false;
            }

            __block NSString *start_err = nil;
            dispatch_semaphore_t start_sem = dispatch_semaphore_create(0);
            [m_stream startCaptureWithCompletionHandler:^(NSError *error) {
                if (error != nil) {
                    start_err = [error localizedDescription];
                }
                dispatch_semaphore_signal(start_sem);
            }];
            dispatch_semaphore_wait(
                start_sem, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));

            if (start_err != nil) {
                if (_error_out != nullptr) {
                    *_error_out = [start_err UTF8String];
                }
                m_stream = nil;
                m_output = nil;
                return false;
            }

            m_running.store(true);
            return true;
        } else {
            if (_error_out != nullptr) {
                *_error_out = "ScreenCaptureKit requires macOS 12.3+";
            }
            return false;
        }
    }

    void stop() override {
        if (!m_running.exchange(false)) {
            return;
        }
        if (m_stream != nil) {
            dispatch_semaphore_t sem = dispatch_semaphore_create(0);
            [m_stream stopCaptureWithCompletionHandler:^(NSError *error) {
                (void)error;
                dispatch_semaphore_signal(sem);
            }];
            dispatch_semaphore_wait(
                sem, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC));
            m_stream = nil;
        }
        if (m_output != nil) {
            m_output.queue = nullptr;
            m_output = nil;
        }
        m_queue_dispatch = nil;
    }

    bool is_running() const override { return m_running.load(); }

private:
    screen_capture_options m_opts;
    std::atomic<bool> m_running{false};
    std::atomic<uint64_t> m_seq{0};
    SCStream *m_stream = nil;
    CampCatSCKOutput *m_output = nil;
    dispatch_queue_t m_queue_dispatch = nil;
};

} // namespace

std::unique_ptr<screen_capture_source>
make_sck_capture_source(screen_capture_options _opts) {
    return std::make_unique<sck_capture_source>(std::move(_opts));
}

} // namespace campcat::realtime
