from solin.features.scenes.routing import SceneRoutes, contains_content


def _document() -> dict:
    return dict(
        collectionId="one",
        baseId="camera",
        programId="nested",
        mediaId="media",
        automatic=True,
        scenes=[
            dict(id="camera", layers=[]),
            dict(id="media", layers=[dict(kind="content", visible=True)]),
            dict(id="nested", layers=[dict(kind="scene", sourceId="media", visible=True)]),
        ],
    )


def test_nested_content_is_transient_and_only_a_confirmed_camera_take_persists():
    routes, doc = SceneRoutes(), _document()
    routes.reconcile(doc)
    assert routes.resolve(doc, "projection") == "camera"
    assert routes.presentation(1)
    selection = routes.select(doc, "projection", "nested")
    assert selection.routes["baseId"] == "camera"
    routes.commit(selection)
    assert not routes.presentation(1)
    assert routes.resolve(doc, "projection") == "nested"
    assert routes.resolve(doc, "program") == "media"
    selection = routes.select(doc, "projection", "camera")
    assert routes.resolve(doc, "projection") == "nested"
    routes.commit(selection)
    assert routes.resolve(doc, "projection") == "camera"
    assert not routes.can_return(doc, "projection")
    assert routes.can_return(doc, "program")
    doc["scenes"][-1]["layers"][0]["visible"] = False
    assert not contains_content(doc, "nested")


def test_return_only_and_late_commit_dont_interrupt_current_or_next_visual():
    routes, doc = SceneRoutes(), _document()
    routes.presentation(1)
    change = routes.select(doc, "projection", "nested", return_only=True)
    routes.commit(change)
    doc.update(change.routes)
    assert routes.resolve(doc, "projection") == "media"
    change = routes.select(doc, "projection", "camera")
    routes.presentation(None)
    assert routes.resolve(doc, "projection") == "nested"
    routes.presentation(1)
    routes.commit(change)
    assert routes.resolve(doc, "projection") == "media"


def test_part_chain_restores_other_bus_and_collection_switch_forgets_overrides():
    routes, doc = SceneRoutes(), _document()
    doc["scenes"].extend(dict(id=k, part=True, layers=[]) for k in ("part1", "part2"))
    routes.reconcile(doc)
    for key in ("part1", "part2", "media"):
        change = routes.select(doc, "projection", key)
        doc.update(change.routes)
        routes.commit(change)
        assert routes.resolve(doc, "program") == ("nested" if key == "media" else key)
    routes.presentation(1)
    routes.commit(routes.select(doc, "program", "nested"))
    routes.reconcile(doc | {"collectionId": "two"})
    assert routes.resolve(doc, "program") == "media"


def test_new_visual_retires_even_a_manual_take_still_being_saved():
    routes, doc = SceneRoutes(), _document()
    routes.reconcile(doc)
    routes.presentation(1)
    choice = routes.select(doc, "program", "camera")
    routes.presentation(2)
    routes.commit(choice)
    doc.update(choice.routes)
    assert routes.resolve(doc, "program") == "media"
    routes.presentation(None)
    assert routes.resolve(doc, "program") == "camera"


def test_manual_choice_while_suspended_replaces_only_its_own_return():
    routes, doc = SceneRoutes(), _document()
    routes.reconcile(doc)
    routes.presentation(1)
    hold = routes.automation(doc, False, "media")
    routes.commit(hold)
    doc.update(hold.routes, automatic=False)
    routes.reconcile(doc)
    choice = routes.select(doc, "program", "camera")
    routes.commit(choice)
    doc.update(choice.routes)
    routes.presentation(None)
    assert routes.resolve(doc, "projection") == "media"
    assert routes.resolve(doc, "program") == "camera"
    resume = routes.automation(doc, True, "camera")
    assert resume.routes == dict(baseId="camera", programId="camera")


def test_suspended_return_follows_replacement_and_does_not_leak_across_collections():
    routes, doc = SceneRoutes(), _document()
    routes.reconcile(doc)
    routes.presentation(1)
    hold = routes.automation(doc, False, "media")
    routes.commit(hold)
    doc.update(hold.routes, automatic=False)
    routes.replace("nested", "camera")
    doc["scenes"].pop()
    routes.reconcile(doc)
    assert routes.automation(doc, True, "media").routes["programId"] == "camera"
    doc["collectionId"] = "other"
    routes.reconcile(doc)
    assert routes.automation(doc, True, "media").routes["programId"] == "media"
