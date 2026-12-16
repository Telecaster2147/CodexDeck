from codex_auto.home_delete import inventory


def test_inventory_measures_link_without_traversing_target(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    (main / "sessions").mkdir()
    (main / "sessions" / "shared").write_bytes(b"shared content")
    home = tmp_path / "home"
    home.mkdir()
    (home / "sessions").symlink_to(main / "sessions")
    (home / "generated_images").mkdir()
    (home / "generated_images" / "unique.png").write_bytes(b"image")
    (home / ".migration-backup").write_bytes(b"backup")

    plan = inventory(home, main, b"")
    assert [(item.name, item.count, item.bytes) for item in plan.protected] == [
        (".migration-backup", 1, 6), ("generated_images", 1, 5),
    ]
    shared = next(item for item in plan.items if item.action == "shared")
    assert shared.name == "sessions"
    assert shared.count == 1
    assert shared.bytes == (home / "sessions").lstat().st_size
