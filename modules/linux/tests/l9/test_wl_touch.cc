// SPDX-License-Identifier: Apache-2.0
// L9: the touch screen reaches the Linux apps of a container.
//
// Drives the pinned compositor's seat the way WaylandView feeds it from Android's MotionEvents
// (wl/seat.h: touchDown/touchMotion/touchUp/touchFrame/touchCancel, window pixels) and reads what
// a real wl_touch client gets. The second screen of the Thor is its touch screen, so these are the
// events that make a Linux app on that panel tappable.
//
// The harness binds wl_touch through patches/PcWayland/0006-pcwayland-test-harness-touch.patch.
#include "tests/check.hh"
#include "tests/harness.hh"
#include "wl/seat.h"

using namespace test;

namespace {

struct Fixture {
    FakeScene scene;
    pcwl::Server server;
    TestClient client;
    ClientWindow* window = nullptr;
    pcwl::WindowId id = 0;

    // withTouch: the client binds wl_touch, as GTK 3/4, Qt 6 and xwayland-satellite do. Without it,
    // the client only has a pointer and the first finger has to drive it.
    explicit Fixture(double density = 1.0, bool withTouch = true) : server(scene, configFor(density)), client(server) {
        server.seat().setInputDevices(true, false);
        client.pointer();
        window = client.createToplevel();
        client.show(window, 400, 300);
        id = lastWindow(scene);
        server.attachWindow(id, 800, 600);
        if (withTouch) client.touch();
        client.roundtrip();
    }

    static pcwl::ServerConfig configFor(double density) {
        pcwl::ServerConfig c;
        c.density = density;
        return c;
    }

    pcwl::Seat& seat() { return server.seat(); }

    bool logged(const std::string& event) const {
        for (const auto& e : client.events.log) {
            if (e == event) return true;
        }
        return false;
    }
};

}  // namespace

static void fingersReachWlTouchInTheSurfaceSLogicalCoordinates() {
    Fixture f(2.0);
    f.seat().touchDown(f.id, 7, 100, 60, 10);
    f.seat().touchMotion(f.id, 7, 120, 80, 20);
    f.client.roundtrip();
    CHECK(f.client.events.touchSurface == f.window->surface);
    CHECK(f.logged("touch-down 7 50.00 30.00"));
    CHECK(f.logged("touch-motion 7 60.00 40.00"));
    f.seat().touchUp(f.id, 7, 30);
    f.client.roundtrip();
    CHECK(f.logged("touch-up 7"));
}

static void everyBatchOfSamplesIsOneFrame() {
    Fixture f;
    f.seat().touchDown(f.id, 7, 40, 30, 10);
    f.seat().touchFrame();
    f.client.roundtrip();
    CHECK(f.logged("touch-frame"));
}

static void aCancelledFingerEndsWithoutAnUp() {
    Fixture f;
    f.seat().touchDown(f.id, 7, 40, 30, 10);
    f.seat().touchCancel(f.id);
    f.client.roundtrip();
    CHECK(f.logged("touch-cancel"));
    CHECK(!f.logged("touch-up 7"));
}

static void aClientWithoutWlTouchGetsThePointer() {
    Fixture f(1.0, false);
    f.seat().touchDown(f.id, 7, 40, 30, 10);
    f.client.roundtrip();
    CHECK(f.logged("motion"));
    CHECK(f.logged("button 272 1"));
    f.seat().touchUp(f.id, 7, 20);
    f.client.roundtrip();
    CHECK(f.logged("button 272 0"));
    CHECK(!f.logged("touch-down 7 40.00 30.00"));
}

int main() {
    RUN(fingersReachWlTouchInTheSurfaceSLogicalCoordinates);
    RUN(everyBatchOfSamplesIsOneFrame);
    RUN(aCancelledFingerEndsWithoutAnUp);
    RUN(aClientWithoutWlTouchGetsThePointer);
    return CHECK_DONE();
}
