"""Exercise the injected script in an isolated, offline browser document."""

import os
import subprocess
import sys
from pathlib import Path


def test_browser_controls_and_message_round_trip():
    # Isolate WebEngine's application type, startup and shutdown from the Qt Quick suite.
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        check=True,
        timeout=30,
    )


def exercise_page():
    from PySide6.QtCore import QEventLoop, QUrl
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    from solin.features.browser.document import page_script, parse_targets

    app = QApplication([])
    view = QWebEngineView()
    view.resize(640, 480)
    view.show()
    loop = QEventLoop()
    view.loadFinished.connect(loop.quit)
    view.setHtml(
        """
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
        <style>
            body { margin: 0 }
            main { position: relative; overflow: auto; width: 400px; height: 240px }
            main::after { content: ""; display: block; height: 600px }
            img, video { position: absolute; top: 40px; width: 300px; height: 200px }
        </style>
        <main>
        <video title="Clip"><source src="../clip.mp4"></video>
        <img alt="Photo" src="photo.jpg?token=a%2Fb" width="300" height="200">
        </main>
        """,
        QUrl("https://example.org/gallery/"),
    )
    loop.exec()

    def evaluate(script: str):
        results = []

        def finished(value):
            results.append(value)
            loop.quit()

        view.page().runJavaScript(script, 0, finished)
        loop.exec()
        return results[0]

    evaluate("""
        const messages = [];
        window.nativeWebView = {postMessage: message => messages.push(JSON.stringify(message))};
        const controls = () => Array.from(document.querySelectorAll("*")).filter(el => el.shadowRoot);
        function hover() {
            const target = document.elementFromPoint(100, 100);
            target.dispatchEvent(new MouseEvent("mouseover", {clientX: 100, clientY: 100, bubbles: true}));
        }
        function context(x, y) {
            return document.elementFromPoint(x, y).dispatchEvent(new MouseEvent("contextmenu",
                {clientX:x, clientY:y, cancelable:true, bubbles:true}));
        }
        const check = kind => window[Symbol.for("solin.document")].check(kind);
    """)

    def read():
        return parse_targets(evaluate("messages.pop()"))

    assert evaluate(page_script(True, False)) is True
    evaluate("hover()")
    hit = read()
    assert not hit["menu"]
    assert hit["items"] == [
        {"url": "https://example.org/gallery/photo.jpg?token=a%2Fb", "title": "Photo", "kind": "image"},
        {"url": "https://example.org/clip.mp4", "title": "Clip", "kind": "video"},
    ]
    assert evaluate("hover(); messages.length") == 0
    assert evaluate("controls().length") == 1
    assert evaluate("controls()[0].shadowRoot.querySelector('#spot').hidden") is False
    assert evaluate("context(100,100)") is False
    menu = read()
    assert menu["menu"] and menu["items"] == hit["items"]
    assert evaluate("context(420,100)") is True
    evaluate(page_script(False, True))
    assert evaluate("hover(); context(100,100)") is True
    assert evaluate("controls()[0].shadowRoot.querySelector('#spot').hidden") is True
    assert not evaluate("check('image')")
    evaluate(page_script(False, False))
    evaluate("hover()")
    assert read() == hit

    def scroll(offset: int):
        view.titleChanged.connect(loop.quit)
        evaluate(f"""
            document.querySelector('main').scrollTop = {offset};
            requestAnimationFrame(() => requestAnimationFrame(() => document.title = '{offset}'));
        """)
        if view.title() != str(offset):
            loop.exec()
        view.titleChanged.disconnect(loop.quit)

    scroll(20)
    moved = read()
    top, after = hit["y"], moved["y"]
    assert isinstance(top, float) and isinstance(after, float) and after < top
    assert moved["items"] == hit["items"]
    scroll(180)
    assert evaluate("JSON.parse(messages.pop())") == "solin.media.leave"
    scroll(0)
    assert read() == hit
    evaluate("document.querySelector('img').src = 'logo.%73vg'")
    assert evaluate("context(100,100)") is False
    assert read()["items"] == [{"url": "https://example.org/clip.mp4", "title": "Clip", "kind": "video"}]
    evaluate("""
        document.querySelector("video").remove();
        document.querySelector("img").src = "other.jpg";
    """)
    assert not evaluate("check('image') || check('video')")
    evaluate("hover()")
    assert read()["items"] == [
        {"url": "https://example.org/gallery/other.jpg", "title": "Photo", "kind": "image"}
    ]
    assert evaluate("check('image')") == "https://example.org/gallery/other.jpg"
    for path in ("logo.svg", "logo%2Esvg", "logo.%53VGZ", "bad%ZZ.png", "preview.pdf", "clip.mp4"):
        evaluate(f"document.querySelector('img').src = 'https://example.org/{path}'")
        assert evaluate("context(100,100)") is True, path
    evaluate("document.querySelector('img').src = 'https://example.org/ph%20oto.jpg?key=a%2Fb'")
    assert evaluate("context(100,100)") is False
    assert read()["items"] == [
        {"url": "https://example.org/ph%20oto.jpg?key=a%2Fb", "title": "Photo", "kind": "image"}
    ]
    evaluate("document.querySelector('img').src = 'javascript:alert(1)'")
    assert evaluate("hover(); context(100,100)") is True
    evaluate(page_script(True, True))
    # Sample the transition itself, independent of the machine's frame rate.
    assert evaluate("""
        const spot = controls()[0].shadowRoot.querySelector('#spot');
        const pointer = spot.parentElement;
        const target = document.elementFromPoint(100, 100);
        const scale = () => Number.parseFloat(getComputedStyle(spot, '::before').scale) || 1;
        const initial = scale();
        const motion = matchMedia('(prefers-reduced-motion: no-preference)').matches;
        target.style.cursor = 'pointer';
        hover();
        scale();
        const grow = spot.getAnimations({subtree:true}).find(a => a.transitionProperty === 'scale');
        if (grow) {
            grow.pause();
            grow.currentTime = grow.effect.getTiming().duration / 2;
        }
        const halfway = scale();
        grow?.finish();
        motion ? halfway > initial && halfway < scale() : scale() > initial;
    """)
    evaluate(page_script(True, True, spotlight=True))
    assert evaluate("""
        function finishTransitions() {
            for (const animation of pointer.getAnimations({subtree:true}))
                if (animation.transitionProperty) animation.finish();
        }
        finishTransitions();
        getComputedStyle(pointer, '::after').opacity === '1' &&
            getComputedStyle(spot).opacity === '0' && document.elementFromPoint(100, 100) === target;
    """)
    evaluate(page_script(True, True))
    assert evaluate("""
        finishTransitions();
        getComputedStyle(pointer, '::after').opacity === '0' && getComputedStyle(spot).opacity === '1';
    """)
    view.close()
    app.processEvents()


if __name__ == "__main__":
    exercise_page()
