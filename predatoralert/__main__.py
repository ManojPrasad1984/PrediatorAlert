import os

if __name__ == "__main__":
    # PREDATORALERT_MODE=hub runs the central hub instead (one Docker image, two jobs).
    if os.environ.get("PREDATORALERT_MODE", "").lower() == "hub":
        from predatoralert.hub import main as hub_main

        raise SystemExit(hub_main())
    from predatoralert.app import main

    raise SystemExit(main())
