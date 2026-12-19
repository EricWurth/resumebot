"""Only the page's own (main frame) document answering 401, 403 or 429 is a refusal; an embedded frame's is not."""

from types import SimpleNamespace

from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import page_run
from app.jobsearch.browser.recipes.tab_backend import CamoufoxBackend

MAIN, OTHER = object(), object()


class Page:
    main_frame = MAIN
    url = "https://jobs.example.test/p/1"

    def on(self, *_a) -> None:
        pass


def _response(status: int, url: str, frame: object):
    return SimpleNamespace(status=status, url=url, frame=frame, request=SimpleNamespace(resource_type="document"))


def _backend() -> CamoufoxBackend:
    return CamoufoxBackend(driver=None, page=Page())


def test_a_403_document_of_a_sub_frame_is_no_refusal():
    backend = _backend()
    backend._note(_response(200, "https://jobs.example.test/p/1", MAIN))
    backend._note(_response(403, "https://widgets.example.test/embed", OTHER))
    assert recipe_interact.refusal(backend.requests(), "jobs.example.test") is None
    assert page_run.Tab.stop(SimpleNamespace(backend=backend, _reported=set(), statuses=(401, 403, 429),
                                                   refused_at=None), "jobs.example.test") is None


def test_a_403_document_of_the_main_frame_is_still_a_refusal():
    backend = _backend()
    backend._note(_response(403, "https://jobs.example.test/p/1", MAIN))
    assert recipe_interact.refusal(backend.requests(), "jobs.example.test") == (403, "https://jobs.example.test/p/1")
