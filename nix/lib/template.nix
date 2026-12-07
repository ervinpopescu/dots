{ lib }:
let
  stripLeadingWsOnce =
    s:
    if lib.hasPrefix " " s then
      lib.removePrefix " " s
    else if lib.hasPrefix "\t" s then
      lib.removePrefix "\t" s
    else if lib.hasPrefix "\n" s then
      lib.removePrefix "\n" s
    else if lib.hasPrefix "\r" s then
      lib.removePrefix "\r" s
    else
      null;

  stripTrailingWsOnce =
    s:
    if lib.hasSuffix " " s then
      lib.removeSuffix " " s
    else if lib.hasSuffix "\t" s then
      lib.removeSuffix "\t" s
    else if lib.hasSuffix "\n" s then
      lib.removeSuffix "\n" s
    else if lib.hasSuffix "\r" s then
      lib.removeSuffix "\r" s
    else
      null;

  trimLeftWs =
    s:
    let
      next = stripLeadingWsOnce s;
    in
    if next == null then s else trimLeftWs next;

  trimRightWs =
    s:
    let
      next = stripTrailingWsOnce s;
    in
    if next == null then s else trimRightWs next;

  trimWs = s: trimRightWs (trimLeftWs s);

  # Render every non-nested `open ... close` Go-template block in `text`,
  # honoring Go `text/template` whitespace-trim markers (`{{-` and `-}}`).
  # When `elseTag` is non-null, selects the branch before/after `elseTag`.
  renderBlock =
    {
      open,
      elseTag ? null,
      close,
      condition,
    }:
    text:
    let
      trimBeforeOpen = lib.hasPrefix "{{-" open;
      trimAfterOpen = lib.hasSuffix "-}}" open;
      trimBeforeElse = elseTag != null && lib.hasPrefix "{{-" elseTag;
      trimAfterElse = elseTag != null && lib.hasSuffix "-}}" elseTag;
      trimBeforeClose = lib.hasPrefix "{{-" close;
      trimAfterClose = lib.hasSuffix "-}}" close;

      chunks = lib.splitString open text;
      head = builtins.head chunks;
      tail = builtins.tail chunks;

      step =
        acc: chunk:
        let
          closeParts = lib.splitString close chunk;
          body = builtins.head closeParts;
          afterRaw = lib.concatStringsSep close (builtins.tail closeParts);
          before = if trimBeforeOpen then trimRightWs acc else acc;
          after = if trimAfterClose then trimLeftWs afterRaw else afterRaw;
          selected =
            if elseTag == null then
              let
                then0 = if trimAfterOpen then trimLeftWs body else body;
                thenFinal = if trimBeforeClose then trimRightWs then0 else then0;
              in
              if condition then thenFinal else ""
            else
              let
                elseParts = lib.splitString elseTag body;
                then0 = if trimAfterOpen then trimLeftWs (builtins.head elseParts) else builtins.head elseParts;
                thenFinal = if trimBeforeElse then trimRightWs then0 else then0;
                else0 =
                  if trimAfterElse then trimLeftWs (builtins.elemAt elseParts 1) else builtins.elemAt elseParts 1;
                elseFinal = if trimBeforeClose then trimRightWs else0 else else0;
              in
              assert builtins.length elseParts == 2;
              if condition then thenFinal else elseFinal;
        in
        assert builtins.length closeParts >= 2;
        before + selected + after;
    in
    assert builtins.length chunks >= 2;
    builtins.foldl' step head tail;

  # Render a Go template supporting arbitrarily nested `if` / `else if` / `else`
  # / `end` blocks, Go whitespace-trim markers (`{{-` and `-}}`), and literal
  # value lookups from `values`. Condition expressions are looked up verbatim in
  # `conditions`, failing evaluation if an active branch uses an unknown tag.
  renderTemplate =
    {
      conditions ? { },
      values ? { },
    }:
    text:
    let
      openParts = lib.splitString "{{" text;
      rawPairs = map (
        part:
        let
          closeParts = lib.splitString "}}" part;
          tagRaw = builtins.head closeParts;
          after = lib.concatStringsSep "}}" (builtins.tail closeParts);
          trimLeft = lib.hasPrefix "-" tagRaw;
          trimRight = lib.hasSuffix "-" tagRaw;
          body0 = if trimLeft then lib.removePrefix "-" tagRaw else tagRaw;
          body1 = if trimRight then lib.removeSuffix "-" body0 else body0;
        in
        assert builtins.length closeParts >= 2;
        {
          tag = {
            body = trimWs body1;
            inherit trimLeft trimRight;
          };
          inherit after;
        }
      ) (builtins.tail openParts);

      # Apply Go's lexical whitespace trimming to adjacent literal segments
      # before control-flow evaluation.
      pairCount = builtins.length rawPairs;
      firstText =
        let
          raw = builtins.head openParts;
        in
        if pairCount > 0 && (builtins.head rawPairs).tag.trimLeft then trimRightWs raw else raw;

      trimmedPairs = lib.imap0 (
        idx: pair:
        let
          nextTrimLeft = idx + 1 < pairCount && (builtins.elemAt rawPairs (idx + 1)).tag.trimLeft;
          after0 = if pair.tag.trimRight then trimLeftWs pair.after else pair.after;
          after1 = if nextTrimLeft then trimRightWs after0 else after0;
        in
        {
          inherit (pair) tag;
          after = after1;
        }
      ) rawPairs;

      step =
        state: pair:
        let
          body = pair.tag.body;
          inherit (state) stack;
          parentActive = stack == [ ] || (builtins.head stack).active;
          nextStack =
            if lib.hasPrefix "if " body then
              let
                expr = trimWs (lib.removePrefix "if " body);
                cond =
                  if parentActive then
                    assert builtins.hasAttr expr conditions;
                    conditions.${expr}
                  else
                    false;
              in
              [
                {
                  inherit parentActive;
                  matched = cond;
                  active = parentActive && cond;
                }
              ]
              ++ stack
            else if lib.hasPrefix "else if " body then
              let
                top = builtins.head stack;
                rest = builtins.tail stack;
                expr = trimWs (lib.removePrefix "else if " body);
                cond =
                  if top.parentActive && !top.matched then
                    assert builtins.hasAttr expr conditions;
                    conditions.${expr}
                  else
                    false;
              in
              assert stack != [ ];
              [
                {
                  inherit (top) parentActive;
                  matched = top.matched || cond;
                  active = top.parentActive && !top.matched && cond;
                }
              ]
              ++ rest
            else if body == "else" then
              let
                top = builtins.head stack;
                rest = builtins.tail stack;
              in
              assert stack != [ ];
              [
                {
                  inherit (top) parentActive;
                  matched = true;
                  active = top.parentActive && !top.matched;
                }
              ]
              ++ rest
            else if body == "end" then
              assert stack != [ ];
              builtins.tail stack
            else
              stack;

          isControl =
            lib.hasPrefix "if " body || lib.hasPrefix "else if " body || body == "else" || body == "end";

          valueOut =
            if isControl || !parentActive then
              ""
            else
              assert builtins.hasAttr body values;
              values.${body};

          afterActive = nextStack == [ ] || (builtins.head nextStack).active;
          afterOut = if afterActive then pair.after else "";
        in
        {
          out = state.out + valueOut + afterOut;
          stack = nextStack;
        };

      finalState = builtins.foldl' step {
        out = firstText;
        stack = [ ];
      } trimmedPairs;
    in
    assert finalState.stack == [ ];
    finalState.out;
in
{
  inherit renderBlock renderTemplate;
}
