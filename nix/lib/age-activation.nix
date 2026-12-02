{ lib, pkgs }:
{
  # Shell for a home.activation step that decrypts an age file with a local
  # identity and atomically writes it into $HOME. The plaintext never enters
  # /nix/store; only the ciphertext (already public in git) does.
  #
  # With `prefix`/`suffix` (store files of public text), the plaintext is
  # trimmed of surrounding whitespace and spliced between them, matching
  # chezmoi's `include ... | decrypt | trim`. Without them the decrypted
  # bytes are written unchanged. If decryption is impossible, an existing
  # target is kept; otherwise `fallback` (if any) is installed.
  decryptToHome =
    {
      name,
      source,
      target,
      identity,
      mode ? "0600",
      prefix ? null,
      suffix ? null,
      fallback ? null,
    }:
    let
      catPrefix = lib.optionalString (prefix != null) "cat ${prefix}";
      catSuffix = lib.optionalString (suffix != null) "cat ${suffix}";

      splicedWrite = ''
        _age_text=$(<"$_age_plain")
        _age_text=''${_age_text#"''${_age_text%%[![:space:]]*}"}
        _age_text=''${_age_text%"''${_age_text##*[![:space:]]}"}
        {
          ${catPrefix}
          printf '%s' "$_age_text"
          ${catSuffix}
        } >"$_age_out"
      '';
      plainWrite = ''
        cat -- "$_age_plain" >"$_age_out"
      '';
      write = if prefix != null || suffix != null then splicedWrite else plainWrite;

      installFallback = lib.optionalString (fallback != null) ''
        if [[ ! -e $_age_target ]]; then
          mkdir -p -- "$_age_dir"
          install -m ${mode} ${fallback} "$_age_target"
        fi
      '';
    in
    ''
      (
        _age_target=${lib.escapeShellArg target}
        _age_identity=${lib.escapeShellArg identity}
        _age_dir=$(dirname -- "$_age_target")
        _age_plain=
        _age_out=
        cleanup_age_tmp() {
          rm -f -- "''${_age_plain:-}" "''${_age_out:-}"
        }
        trap cleanup_age_tmp EXIT

        if [[ -v DRY_RUN ]]; then
          echo "Would decrypt ${name} into $_age_target"
        elif [[ -r $_age_identity ]]; then
          mkdir -p -- "$_age_dir"
          _age_plain=$(mktemp "$_age_dir/.${name}.plain.XXXXXX")
          _age_out=$(mktemp "$_age_dir/.${name}.XXXXXX")
          if ${pkgs.age}/bin/age --decrypt -i "$_age_identity" ${source} >"$_age_plain"; then
            ${write}
            chmod ${mode} "$_age_out"
            mv -f -- "$_age_out" "$_age_target"
            _age_out=
          else
            warnEcho "Could not decrypt ${name} with $_age_identity; leaving $_age_target unchanged."
            ${installFallback}
          fi
        else
          warnEcho "Age identity $_age_identity is missing; ${name} was not decrypted."
          ${installFallback}
        fi
      )
    '';
}
