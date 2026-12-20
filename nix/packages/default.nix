{
  lib,
  rustPlatform,
  fetchFromGitHub,
  git,
  fetchurl,
  stdenvNoCC,
  makeWrapper,
  python3,
  djvulibre,
  epubcheck,
  ghostscript,
  imagemagick,
  ocrmypdf,
  pandoc,
  poppler-utils,
  tesseract,
}:
let
  crabboxArchives = {
    "aarch64-darwin" = {
      name = "crabbox_0.85.1_darwin_arm64.tar.gz";
      hash = "sha256-MNgr6Kfh4iZtEt/6P2bg6RGcXTT7rdViEIxL7MRjVE8=";
    };
    "x86_64-linux" = {
      name = "crabbox_0.85.1_linux_amd64.tar.gz";
      hash = "sha256-dfGwfGgTUYtw/749IJinFR2tBbVP/+zf2ZekowtjX/E=";
    };
    "aarch64-linux" = {
      name = "crabbox_0.85.1_linux_arm64.tar.gz";
      hash = "sha256-iK+acrSLCuYm/gs0ozm8PhQ4ZEYp780KbFmT+p9whHQ=";
    };
  };
  crabboxArchive = crabboxArchives.${stdenvNoCC.hostPlatform.system};
in
{
  zoetrope = rustPlatform.buildRustPackage {
    pname = "zoetrope";
    version = "0.2.0-7a784a7";
    src = fetchFromGitHub {
      owner = "zhangys2";
      repo = "zoetrope";
      rev = "7a784a772df230445ac24d4a74d6b2cc990fad7b";
      hash = "sha256-MetzOGFUeA/MFdu6f4BdLNHkzGRpOoUyF6DxAQHmPgE=";
    };
    cargoHash = "sha256-6k+f07IusOyTudHsiOsBQGg00gd6NGP7nJU51inlfxU=";
    # The source archive omits fixtures needed by this test; the other 218 tests run.
    checkFlags = [ "--skip=provider::tests::open_finds_every_file_of_a_fixture_session" ];
    meta = {
      description = "Pi provider support for Zoetrope";
      homepage = "https://github.com/zhangys2/zoetrope";
      license = lib.licenses.mit;
      mainProgram = "zoe";
    };
  };

  ghzinga = rustPlatform.buildRustPackage {
    pname = "ghzinga";
    version = "0.5.1";
    src = fetchFromGitHub {
      owner = "osolmaz";
      repo = "ghzinga";
      rev = "6ed5266b20dd9eba362b84b982907a49111b519d";
      hash = "sha256-spQFJyim32rJ0eY5uAhOM5UJKgWDdyvbV9nkRPQloZ0=";
    };
    cargoHash = "sha256-BovekIK4DmvgG1aR3dhdBGMQVDxZ7lcLiUegFkVm3j0=";
    cargoBuildFlags = [
      "--package"
      "ghzinga"
    ];
    nativeBuildInputs = [ git ];
    postPatch = "patchShebangs plugins/herdr/test";
    checkFlags = [ "--test-threads=1" ];
    meta = {
      description = "Terminal GitHub issue and pull request viewer";
      homepage = "https://github.com/osolmaz/ghzinga";
      license = lib.licenses.mit;
      mainProgram = "gzg";
    };
  };

  crabbox = stdenvNoCC.mkDerivation {
    pname = "crabbox";
    version = "0.85.1";
    src = fetchurl {
      url = "https://github.com/openclaw/crabbox/releases/download/v0.85.1/${crabboxArchive.name}";
      inherit (crabboxArchive) hash;
    };
    dontBuild = true;
    installPhase = ''
      install -Dm755 "$PWD/../crabbox" "$out/bin/crabbox"
    '';
    meta = {
      description = "Run coding agents in isolated containers";
      homepage = "https://github.com/openclaw/crabbox";
      license = lib.licenses.mit;
      mainProgram = "crabbox";
      platforms = builtins.attrNames crabboxArchives;
    };
  };

  ebook-pipeline =
    let
      tesseractWithLangs = tesseract.override {
        enableLanguages = [
          "eng"
          "ron"
        ];
      };
      pyEnv = python3.withPackages (ps: [
        ps.beautifulsoup4
        ps.lxml
        ps.pillow
        ps.pymupdf
        ps.striprtf
      ]);
      skillDir = ../../dot_agents/skills/ebook-pipeline;
      # Only package sources and the CSS template; never local __pycache__.
      src = lib.fileset.toSource {
        root = skillDir;
        fileset = lib.fileset.unions [
          (lib.fileset.fileFilter (f: f.hasExt "py") (skillDir + "/ebook_pipeline"))
          (skillDir + "/templates/universal.css")
        ];
      };
      runtimePath = lib.makeBinPath [
        djvulibre
        epubcheck
        ghostscript
        imagemagick
        ocrmypdf
        pandoc
        poppler-utils
        tesseractWithLangs
      ];
    in
    stdenvNoCC.mkDerivation {
      pname = "ebook-pipeline";
      version = "1.0.0";
      inherit src;
      nativeBuildInputs = [ makeWrapper ];
      installPhase = ''
        mkdir -p "$out/share/ebook-pipeline"
        cp -r ebook_pipeline templates "$out/share/ebook-pipeline/"
        makeWrapper "${pyEnv}/bin/python3" "$out/bin/ebook-pipeline" \
          --add-flags "-m ebook_pipeline" \
          --prefix PYTHONPATH : "$out/share/ebook-pipeline" \
          --prefix PATH : "${runtimePath}" \
          --set-default TESSDATA_PREFIX "${tesseractWithLangs}/share/tessdata"
      '';
      meta = {
        description = "Deterministic EPUB 3.3 and searchable DjVu ebook pipeline";
        license = lib.licenses.mit;
        mainProgram = "ebook-pipeline";
      };
    };
}
