#include "app/ui/macos_ime.h"

#import <Cocoa/Cocoa.h>
#import <objc/runtime.h>

#define GLFW_EXPOSE_NATIVE_COCOA
#include <GLFW/glfw3.h>
#include <GLFW/glfw3native.h>

#include <imgui.h>

#include <string>

namespace {

/// Caret rect in the content view's own coordinates, published by ImGui each
/// frame. Cocoa screens are queried on the main thread, same as the renderer.
NSRect g_caret_rect = NSMakeRect(0.0, 0.0, 0.0, 0.0);
NSView *g_text_view = nil;

/// The composition GLFW is holding. Its content view stores the marked text but
/// nothing ever draws it, so without publishing this the pinyin is invisible.
std::string g_preedit;
/// UTF-16 length of the composition, the unit `markedRange` deals in.
NSUInteger g_marked_len = 0;
NSRange g_selected_range = NSMakeRange(NSNotFound, 0);
std::size_t g_selection_start = 0;
std::size_t g_selection_end = 0;

IMP g_orig_set_marked = nullptr;
IMP g_orig_unmark = nullptr;
IMP g_orig_insert = nullptr;
IMP g_orig_key_down = nullptr;

/// Answers the IME's "where is the caret" query. Must return screen
/// coordinates, which is what the caller positions the candidate window from.
NSRect first_rect_for_character_range(id, SEL, NSRange, NSRangePointer) {
  if (g_text_view == nil) {
    return NSMakeRect(0.0, 0.0, 0.0, 0.0);
  }
  const NSRect in_window = [g_text_view convertRect:g_caret_rect toView:nil];
  return [g_text_view.window convertRectToScreen:in_window];
}

/// ImGui reports the caret as y-down from the content area's top-left, which is
/// not the view's axis when it is not flipped; ask the view instead of assuming.
void set_ime_data(ImGuiContext *, ImGuiViewport *,
                  ImGuiPlatformImeData *_data) {
  if (g_text_view == nil) {
    return;
  }
  if (!_data->WantVisible) {
    if (!g_preedit.empty()) {
      [g_text_view.inputContext discardMarkedText];
      [(id<NSTextInputClient>)g_text_view unmarkText];
    }
    return;
  }
  const float view_h = static_cast<float>(g_text_view.bounds.size.height);
  const float y = g_text_view.isFlipped
                      ? _data->InputPos.y
                      : view_h - _data->InputPos.y - _data->InputLineHeight;
  g_caret_rect = NSMakeRect(_data->InputPos.x, y, 1.0, _data->InputLineHeight);
}

/// Records what GLFW is holding as the composition. The original implementation
/// must still run, or GLFW's own markedText/hasMarkedText state goes stale.
void set_marked_text(id _self, SEL _cmd, id _string, NSRange _sel, NSRange _repl) {
  NSString *text = [_string isKindOfClass:[NSAttributedString class]]
                       ? [_string string]
                       : _string;
  const char *utf8 = [text UTF8String];
  g_preedit = (utf8 != nullptr) ? utf8 : "";
  g_marked_len = [text length];
  const NSUInteger start = MIN(_sel.location, g_marked_len);
  const NSUInteger end = start + MIN(_sel.length, g_marked_len - start);
  g_selected_range = g_marked_len == 0 ? NSMakeRange(NSNotFound, 0)
                                      : NSMakeRange(start, end - start);
  g_selection_start = [[text substringToIndex:start]
      lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
  g_selection_end = [[text substringToIndex:end]
      lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
  reinterpret_cast<void (*)(id, SEL, id, NSRange, NSRange)>(g_orig_set_marked)(
      _self, _cmd, _string, _sel, _repl);
}

/// The IME dropped or cancelled the composition.
void unmark_text(id _self, SEL _cmd) {
  g_preedit.clear();
  g_marked_len = 0;
  g_selected_range = NSMakeRange(NSNotFound, 0);
  reinterpret_cast<void (*)(id, SEL)>(g_orig_unmark)(_self, _cmd);
}

/// The composition was committed. The characters themselves reach ImGui through
/// GLFW's char callback as usual.
///
/// GLFW's own `insertText:` leaves its marked text in place, so `hasMarkedText`
/// keeps answering YES after a commit — the IME then believes a composition is
/// still live. Clear it, which is what the protocol says a commit means.
void insert_text(id _self, SEL _cmd, id _string, NSRange _repl) {
  reinterpret_cast<void (*)(id, SEL, id, NSRange)>(g_orig_insert)(_self, _cmd,
                                                                 _string, _repl);
  unmark_text(_self, @selector(unmarkText));
}

/// GLFW reports the marked range one character short, so a single-letter
/// composition answers `(0, 0)` — an empty range — while `hasMarkedText` still
/// answers YES. The IME reads that as "no composition" and hands Backspace back
/// to the client instead of dropping the letter, which is why the last pinyin
/// needed a second press. Answer both methods from the same counter.
NSRange marked_range(id, SEL) {
  if (g_marked_len == 0) {
    return NSMakeRange(NSNotFound, 0);
  }
  return NSMakeRange(0, g_marked_len);
}

NSRange selected_range(id, SEL) { return g_selected_range; }

void do_command_by_selector(id _self, SEL, SEL _selector) {
  if (_selector != @selector(deleteBackward:) || g_preedit.empty()) {
    return;
  }
  NSString *text = [NSString stringWithUTF8String:g_preedit.c_str()];
  NSRange remove = g_selected_range;
  if (remove.length == 0) {
    if (remove.location == 0 || remove.location == NSNotFound) {
      return;
    }
    remove = [text rangeOfComposedCharacterSequenceAtIndex:remove.location - 1];
  }
  NSString *updated = [text stringByReplacingCharactersInRange:remove withString:@""];
  set_marked_text(_self, @selector(setMarkedText:selectedRange:replacementRange:),
                  updated, NSMakeRange(remove.location, 0),
                  NSMakeRange(NSNotFound, 0));
}

/// GLFW hands every key to ImGui before the IME sees it, so a Backspace that is
/// only meant to trim the composition also deletes a character ImGui already
/// holds, and the Enter that commits one sends. While a composition is live the
/// keys belong to the IME, so keep ImGui out of it; `insertText:`/`unmarkText`
/// are what end the composition and hand normal handling back.
void key_down(id _self, SEL _cmd, NSEvent *_event) {
  if (!g_preedit.empty()) {
    [_self interpretKeyEvents:@[_event]];
    return;
  }
  reinterpret_cast<void (*)(id, SEL, id)>(g_orig_key_down)(_self, _cmd, _event);
}

struct view_override {
  SEL selector;
  IMP replacement;
  IMP *original = nullptr;
};

Class ime_view_class(Class _base) {
  const view_override overrides[] = {
      {@selector(firstRectForCharacterRange:actualRange:),
       reinterpret_cast<IMP>(first_rect_for_character_range)},
      {@selector(setMarkedText:selectedRange:replacementRange:),
       reinterpret_cast<IMP>(set_marked_text), &g_orig_set_marked},
      {@selector(unmarkText), reinterpret_cast<IMP>(unmark_text), &g_orig_unmark},
      {@selector(insertText:replacementRange:), reinterpret_cast<IMP>(insert_text),
       &g_orig_insert},
      {@selector(keyDown:), reinterpret_cast<IMP>(key_down), &g_orig_key_down},
      {@selector(markedRange), reinterpret_cast<IMP>(marked_range)},
      {@selector(selectedRange), reinterpret_cast<IMP>(selected_range)},
      {@selector(doCommandBySelector:), reinterpret_cast<IMP>(do_command_by_selector)},
  };
  Class derived = objc_allocateClassPair(_base, "CampCatInputView", 0);
  if (derived == Nil) {
    return Nil;
  }
  for (const auto &entry : overrides) {
    Method original = class_getInstanceMethod(_base, entry.selector);
    if (original == nullptr ||
        !class_addMethod(derived, entry.selector, entry.replacement,
                         method_getTypeEncoding(original))) {
      objc_disposeClassPair(derived);
      return Nil;
    }
    if (entry.original != nullptr) {
      *entry.original = method_getImplementation(original);
    }
  }
  objc_registerClassPair(derived);
  return derived;
}

} // namespace

void macos_ime_attach(GLFWwindow *_window) {
  if (_window == nullptr) {
    return;
  }
  NSWindow *window = glfwGetCocoaWindow(_window);
  NSView *view = window.contentView;
  if (view == nil || view == g_text_view) {
    return;
  }

  const Class base = object_getClass(view);
  static const Class subclass = ime_view_class(base);
  if (subclass == Nil || class_getSuperclass(subclass) != base) {
    return;
  }
  object_setClass(view, subclass);
  g_text_view = view;
  ImGui::GetPlatformIO().Platform_SetImeDataFn = set_ime_data;
}

ime_composition macos_ime_preedit() {
  return {g_preedit, g_selection_start, g_selection_end};
}
