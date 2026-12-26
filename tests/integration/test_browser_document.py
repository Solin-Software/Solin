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

    from solin.features.browser.document import page_script, parse_offer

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
        const buttons = () => controls().flatMap(el => Array.from(el.shadowRoot.querySelectorAll("button")));
        function hover() {
            const target = document.elementFromPoint(100, 100);
            for (const type of ["mouseover", "mousemove"])
                target.dispatchEvent(new MouseEvent(type, {clientX: 100, clientY: 100, bubbles: true}));
            return buttons().length;
        }
    """)
    labels = ("Still", "Clip")
    for pair in (("Still", "Movie"), labels):
        assert evaluate(page_script(True, False, pair)) is True
        assert evaluate("hover()") == 2
        assert evaluate("buttons()[1].textContent").startswith(pair[1])
    assert evaluate("messages.length") == 0
    assert evaluate("controls().length") == 1
    assert evaluate("controls()[0].shadowRoot.querySelector('#spot').hidden") is False
    offers = set()
    for index in range(2):
        assert evaluate("hover()") == 2
        message = evaluate(f"buttons()[{index}].click(); messages.pop()")
        offers.add(parse_offer(message))
    assert offers == {
        ("https://example.org/gallery/photo.jpg?token=a%2Fb", "Photo", "image"),
        ("https://example.org/clip.mp4", "Clip", "video"),
    }
    evaluate("hover(); const stale = buttons()[0]")
    evaluate(page_script(False, True, labels))
    assert evaluate("hover()") == 0
    assert evaluate("controls()[0].shadowRoot.querySelector('#spot').hidden") is True
    assert evaluate("stale.click(); messages.length") == 0
    evaluate(page_script(False, False, labels))
    assert evaluate("hover()") == 2
    evaluate(page_script(False, False, labels))
    assert evaluate("buttons().length") == 2

    def scroll(offset: int):
        view.titleChanged.connect(loop.quit)
        evaluate(f"""
            document.querySelector('main').scrollTop = {offset};
            requestAnimationFrame(() => requestAnimationFrame(() => document.title = '{offset}'));
        """)
        if view.title() != str(offset):
            loop.exec()
        view.titleChanged.disconnect(loop.quit)

    top = evaluate("const first = buttons()[0]; first.getBoundingClientRect().top")
    scroll(20)
    assert evaluate("buttons()[0] === first")
    assert evaluate("first.getBoundingClientRect().top") == top - 20
    scroll(180)
    assert evaluate("buttons().length") == 0
    scroll(0)
    assert evaluate("buttons().length") == 2
    # Replacing media under the pointer must not offer an unseen URL.
    evaluate("""
        document.querySelector("video").remove();
        document.querySelector("img").src = "other.jpg";
        buttons().forEach(button => button.click());
    """)
    assert evaluate("messages.length") == 0
    assert evaluate("hover()") == 1
    assert parse_offer(evaluate("buttons()[0].click(); messages.pop()")) == (
        "https://example.org/gallery/other.jpg",
        "Photo",
        "image",
    )
    evaluate("document.querySelector('img').src = 'javascript:alert(1)'")
    assert evaluate("hover()") == 0
    evaluate(page_script(True, True, labels))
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
    evaluate(page_script(True, True, labels, spotlight=True))
    assert evaluate("""
        function finishTransitions() {
            for (const animation of pointer.getAnimations({subtree:true}))
                if (animation.transitionProperty) animation.finish();
        }
        finishTransitions();
        getComputedStyle(pointer, '::after').opacity === '1' &&
            getComputedStyle(spot).opacity === '0' && document.elementFromPoint(100, 100) === target;
    """)
    evaluate(page_script(True, True, labels))
    assert evaluate("""
        finishTransitions();
        getComputedStyle(pointer, '::after').opacity === '0' && getComputedStyle(spot).opacity === '1';
    """)
    view.close()
    app.processEvents()


if __name__ == "__main__":
    exercise_page()
