{ pkgs, ... }:
let
  # GCC and the full Clang wrapper both provide ld.bfd. Expose Clang's
  # compilers without colliding in Home Manager's profile; clangd comes from
  # pkgs.clang-tools (which does not ship ld.bfd).
  clangTools = pkgs.runCommand "clang-tools-only" { } ''
    mkdir -p $out/bin
    for tool in clang clang++; do
      test -x "${pkgs.clang}/bin/$tool"
      ln -s "${pkgs.clang}/bin/$tool" "$out/bin/$tool"
    done
    test -x "${pkgs.clang.cc}/bin/clang-cpp"
    ln -s "${pkgs.clang.cc}/bin/clang-cpp" "$out/bin/clang-cpp"
  '';
in
{
  # This is the intentionally small, shared developer baseline. Project
  # dependencies belong in each project's flake or development shell.
  home.packages = with pkgs; [
    # Git and repository tooling
    gh
    delta
    lazygit

    # Editors and terminal tooling
    neovim
    zsh-completions
    direnv
    just
    just-lsp
    yq-go

    # Language runtimes
    python3
    uv
    nodejs
    go
    # Nix owns the rustup launcher; rustup owns user toolchains and components.
    rustup
    jdk17
    zig

    # Native build tooling
    gcc
    clangTools
    clang-tools
    gnumake
    cmake
    meson
    ninja
    ccache
    pkg-config
    autoconf
    automake
    bison
    flex
    nasm
    swig

    # Repository quality tooling
    pre-commit
    shellcheck
    shfmt
    stylua
    taplo
    ruff
    pyright
    mypy
  ];
}
