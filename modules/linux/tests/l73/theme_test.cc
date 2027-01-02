// SPDX-License-Identifier: Apache-2.0
// L73: host test of pc-portal's theme.cc (Android's role colors as GTK 3, GTK 4 and KDE/Qt files).
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>

#include "theme.h"

using namespace pcportal;

static int failures = 0;
#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
            failures++;                                                          \
        }                                                                        \
    } while (0)

static bool has(const std::string& text, const std::string& part) { return text.find(part) != std::string::npos; }

static std::string slurp(const std::string& path) {
    std::ifstream in(path);
    std::stringstream out;
    out << in.rdbuf();
    return out.str();
}

// A complete palette built from a seed, so two seeds give two different looks.
static std::string paletteText(int seed) {
    std::string out;
    int i = 0;
    for (const char* role : kRequiredRoles) {
        char item[64];
        std::snprintf(item, sizeof item, "%s:#%02x%02x%02x ", role, (seed + i * 7) & 255, (seed * 3 + i * 5) & 255,
                      (seed * 5 + i * 11) & 255);
        out += item;
        i++;
    }
    return out;
}

static Palette paletteOf(int seed) {
    Palette p;
    CHECK(parsePalette(paletteText(seed), p));
    return p;
}

static void testParse() {
    Palette p;
    CHECK(parsePalette("primary:#6750a4 on_primary:#FFFFFF", p));
    CHECK(p.size() == 2);
    CHECK(p["primary"].r == 0x67 && p["primary"].g == 0x50 && p["primary"].b == 0xa4);
    CHECK(p["on_primary"].r == 255);
    // Edge: malformed items are skipped, the valid ones stay.
    Palette q;
    CHECK(parsePalette("bad primary:#12 x:#gggggg :#000000 surface:#010203 primary", q));
    CHECK(q.size() == 1 && q.count("surface") == 1);
    // Error: nothing valid, or nothing at all.
    Palette r;
    CHECK(!parsePalette("", r) && r.empty());
    CHECK(!parsePalette("nonsense", r));
    CHECK(!isComplete(p));
    CHECK(isComplete(paletteOf(1)));
}

static void testGtk() {
    Palette a = paletteOf(10), b = paletteOf(99);
    std::string a4 = gtk4Css(a), b4 = gtk4Css(b), a3 = gtk3Css(a);
    CHECK(has(a4, "@define-color accent_bg_color " + hexOf(a.at("primary")) + ";"));
    CHECK(has(a4, "@define-color window_bg_color " + hexOf(a.at("surface")) + ";"));
    CHECK(has(a4, "@define-color card_bg_color " + hexOf(a.at("surface_container")) + ";"));
    CHECK(has(a3, "@define-color theme_selected_bg_color " + hexOf(a.at("primary")) + ";"));
    CHECK(has(a3, "@define-color theme_bg_color " + hexOf(a.at("surface")) + ";"));
    CHECK(has(a4, "border-radius"));  // the shapes travel with the colors
    // Nothing is fixed: another palette gives another file, and no color of the first survives in it.
    CHECK(a4 != b4);
    CHECK(!has(b4, hexOf(a.at("primary"))));
    CHECK(has(a4, kBlockBegin) && has(a4, kBlockEnd));
}

static void testKde() {
    Palette a = paletteOf(10);
    std::string k = kdeColorScheme(a);
    char want[32];
    std::snprintf(want, sizeof want, "%d,%d,%d", a.at("primary").r, a.at("primary").g, a.at("primary").b);
    CHECK(has(k, "[Colors:Selection]"));
    CHECK(has(k, std::string("BackgroundNormal=") + want));
    for (const char* group : {"[Colors:View]", "[Colors:Window]", "[Colors:Button]", "[Colors:Tooltip]",
                              "[Colors:Complementary]", "[Colors:Header]", "[ColorEffects:Disabled]",
                              "[ColorEffects:Inactive]", "[General]"})
        CHECK(has(k, group));
    CHECK(has(k, "ColorScheme=" + std::string(kSchemeName)));
    CHECK(kdeColorScheme(paletteOf(99)) != k);
}

static void testMerge() {
    std::string ours = "[General]\nColorScheme=Android\n\n[Colors:View]\nBackgroundNormal=1,2,3\n";
    std::string user =
        "[General]\nfixed=Noto Sans\nColorScheme=Breeze\n\n[Icons]\nTheme=breeze\n\n[Colors:View]\nBackgroundNormal=9,9,9\nmine=1\n";
    std::string m = mergeIni(user, ours);
    CHECK(has(m, "[Icons]\nTheme=breeze"));  // a group we do not own stays
    CHECK(has(m, "fixed=Noto Sans"));        // a key of the user inside [General] stays
    CHECK(has(m, "ColorScheme=Android"));
    CHECK(!has(m, "ColorScheme=Breeze"));
    CHECK(has(m, "BackgroundNormal=1,2,3"));
    CHECK(!has(m, "BackgroundNormal=9,9,9"));
    CHECK(!has(m, "mine=1"));  // a color group is owned as a whole
    CHECK(mergeIni(m, ours) == m);  // idempotent
    CHECK(mergeIni("", ours) == ours);

    std::string block = std::string(kBlockBegin) + "\nA\n" + kBlockEnd + "\n";
    std::string c = mergeBlock("button { color: red; }\n", block);
    CHECK(has(c, "button { color: red; }") && has(c, "\nA\n"));
    std::string block2 = std::string(kBlockBegin) + "\nB\n" + kBlockEnd + "\n";
    std::string d = mergeBlock(c, block2);
    CHECK(has(d, "\nB\n") && !has(d, "\nA\n") && has(d, "button { color: red; }"));
    CHECK(mergeBlock(d, block2) == d);
}

static void testApply() {
    char dir[] = "/tmp/l73-home-XXXXXX";
    if (!mkdtemp(dir)) {
        std::fprintf(stderr, "no temp dir\n");
        std::exit(2);
    }
    std::string home = dir;
    Palette a = paletteOf(10);
    ApplyResult r = applyTheme(home, a);
    CHECK(r.ok && r.changed && r.error.empty());
    CHECK(has(slurp(home + "/.config/gtk-4.0/gtk.css"), "accent_bg_color"));
    CHECK(has(slurp(home + "/.config/gtk-3.0/gtk.css"), "theme_bg_color"));
    CHECK(has(slurp(home + "/.local/share/color-schemes/" + kSchemeName + ".colors"), "[Colors:View]"));
    CHECK(has(slurp(home + "/.config/kdeglobals"), "ColorScheme=" + std::string(kSchemeName)));
    // The same palette again changes nothing: no file is touched, so no app is woken for nothing.
    r = applyTheme(home, a);
    CHECK(r.ok && !r.changed);
    // Another palette (light to dark, a new wallpaper) rewrites them.
    r = applyTheme(home, paletteOf(99));
    CHECK(r.ok && r.changed);
    CHECK(!has(slurp(home + "/.config/gtk-4.0/gtk.css"), hexOf(a.at("primary"))));
    // Error: an incomplete palette is refused; a home that cannot be written, or none, is reported.
    Palette partial;
    parsePalette("primary:#6750a4", partial);
    r = applyTheme(home, partial);
    CHECK(!r.ok && !r.error.empty());
    r = applyTheme("/proc/l73-not-writable", a);
    CHECK(!r.ok && !r.error.empty());
    r = applyTheme("", a);
    CHECK(!r.ok && !r.error.empty());
    std::string cmd = "rm -rf '" + home + "'";
    CHECK(std::system(cmd.c_str()) == 0);
}

int main() {
    testParse();
    testGtk();
    testKde();
    testMerge();
    testApply();
    if (failures) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    std::puts("theme: ok");
    return 0;
}
