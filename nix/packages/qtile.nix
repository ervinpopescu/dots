# Qtile with the Python modules that dot_config/qtile imports. The plain
# package cannot load that configuration (no jsonpickle, qtile-extras, ...).
{
  librsvg,
  python3,
  writeTextFile,
}:
let
  env = python3.withPackages (
    ps: with ps; [
      distro
      jsonpickle
      pydantic
      qtile
      qtile-extras
      requests
    ]
  );
in
writeTextFile {
  name = "qtile-${python3.pkgs.qtile.version}";
  destination = "/bin/qtile";
  executable = true;
  text = ''
    #!${env}/bin/python3 -s
    import os
    import sys

    # gdk-pixbuf reads its loader list once. Load the SVG loader for the bar
    # icons only when starting Qtile, then restore the variable so that programs
    # started by Qtile keep the loaders of the host system.
    if sys.argv[1:2] == ["start"]:
        host_loaders = os.environ.get("GDK_PIXBUF_MODULE_FILE")
        os.environ["GDK_PIXBUF_MODULE_FILE"] = (
            "${librsvg}/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache"
        )
        try:
            from cairocffi import pixbuf

            pixbuf.decode_to_image_surface(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
            )
        except Exception as error:
            print(f"qtile: no SVG support: {error}", file=sys.stderr)
        finally:
            if host_loaders is None:
                del os.environ["GDK_PIXBUF_MODULE_FILE"]
            else:
                os.environ["GDK_PIXBUF_MODULE_FILE"] = host_loaders

    from libqtile.scripts.main import main

    sys.exit(main())
  '';
}
