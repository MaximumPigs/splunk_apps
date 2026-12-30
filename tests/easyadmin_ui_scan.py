"""The UX audit's axe scan for easyadmin's UI tests, made once the page's fades have finished.

Splunk Web fades a button's colours over 0.2 s, and axe reads the colours of that moment: a scan made
just after an edit had enabled the Save button could read white text on the pale green half way there
and fail on contrast, while the same page passed a moment later (#478). The same goes for any scan
just after the page changed a control's colours, so easyadmin's UI tests all scan through here.
"""

from splk import ux

# CSS transitions only: a spinner is a CSS animation, which never ends and is not waited for. Asking
# for the animations also applies pending style changes, so a fade about to start is in the list.
_NO_FADE_RUNNING = ("() => document.getAnimations()"
                    ".every(a => !(a instanceof CSSTransition) || a.playState !== 'running')")


def assert_accessible(page, app, view, state):
    """``ux.assert_accessible`` once no CSS transition is running on the page."""
    page.wait_for_function(_NO_FADE_RUNNING)
    return ux.assert_accessible(page, app, view, state)
