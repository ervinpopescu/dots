#!/bin/bash

# Parse arguments
SMALL=0
for arg in "$@"; do
    case "$arg" in
        --small) SMALL=1 ;;
        *)
            echo "Usage: $(basename "$0") [--small]"
            echo "  --small  Resize to 50% and reduce quality to 50%"
            exit 1
            ;;
    esac
done

export SMALL

# Step 1: Build list of files to convert
find . -maxdepth 1 \( -iname '*.RAW' -o -iname '*.ARW' -o -iname '*.CR2' -o -iname '*.CR3' \) ! -name '.*' ! -name '_*' -print0 |
  while IFS= read -r -d '' file; do
    jpg="${file%.*}.jpg"
    [ ! -f "$jpg" ] && [ ! -f "${file%.*}.JPG" ] && echo "$file"
  done >to_convert.txt


# Exit early if there's nothing to convert
if [ ! -s to_convert.txt ]; then
    echo "✅ All files already converted."
    rm to_convert.txt
    exit 0
fi

# Step 2: Count them
total=$(wc -l < to_convert.txt | xargs)
echo "Found $total files to convert."

# Step 3: Show progress and convert in parallel
joblog=".convert_joblog"
rm -f "$joblog"

cleanup() {
    echo
    echo "Interrupted — cleaning up..."
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    rm -f to_convert.txt "$joblog"
    find . -maxdepth 1 -name ".*.stderr" -delete
    exit 1
}
trap cleanup INT TERM


# Define a function to convert a single file and handle its stderr
convert_single_file() {
    local raw_file="$1"
    local jpg_file="${raw_file%.*}.jpg"
    # Create a unique stderr log file name based on the RAW file's base name
    local base_name
    base_name=$(basename "$raw_file")
    local stderr_log=".${base_name}.stderr"

    # Build sips options based on whether --small was requested.
    # sips uses the macOS native RAW engine, which supports CR2/CR3/ARW natively
    # and is significantly faster than dcraw_emu + magick.
    local sips_opts=(-s format jpeg)
    if [ "$SMALL" -eq 1 ]; then
        local orig_width
        orig_width=$(sips -g pixelWidth "$raw_file" 2>>"$stderr_log" | awk '/pixelWidth/{print $2}')
        sips_opts+=(-s formatOptions 50 --resampleWidth "$((orig_width / 2))")
    fi

    sips "${sips_opts[@]}" "$raw_file" --out "$jpg_file" >/dev/null 2>>"$stderr_log"
    local exit_code=$?
    local warning_found=0

    # Check for "Data corrupted" in the stderr log
    if grep -q "Data corrupted" "$stderr_log"; then
        warning_found=1
    fi

    # Clean up the stderr log if no warning or error was found
    if [ "$exit_code" -eq 0 ] && [ "$warning_found" -eq 0 ]; then
        rm "$stderr_log"
    fi

    # If there was an error (non-zero exit code) or a warning, return a non-zero status
    if [ "$exit_code" -ne 0 ] || [ "$warning_found" -ne 0 ]; then
        return 1
    else
        return 0
    fi
}

# Export the function so parallel can use it
export -f convert_single_file

parallel --joblog "$joblog" -j"$(nproc)" --will-cite 'convert_single_file "{}"' < to_convert.txt &
pid=$!

echo "Starting conversion..."

update_progress() {
    if [ -f "$joblog" ]; then
        done_files=$(($(wc -l <"$joblog" 2>/dev/null) - 1))
    else
        done_files=0
    fi
    [ "$done_files" -lt 0 ] && done_files=0
    remaining_files=$((total - done_files))
    if [ "$total" -gt 0 ]; then
        percentage=$((done_files * 100 / total))
    else
        percentage=0
    fi

    echo -ne "done: $done_files / remaining: $remaining_files / total: $total / percentage: $percentage% \r"
}

while kill -0 "$pid" &>/dev/null; do
    update_progress
    sleep 0.5
done

wait $pid
update_progress # Final update to ensure we see 100%

echo # new line after progress bar

# Step 4: Check for errors and clean up
error_log="convert_errors.log"
rm -f "$error_log"

errors=0 # Initialize error count

if [ -f "$joblog" ]; then
    local_errors=$(tail -n +2 "$joblog" | while IFS=$'\t' read -r _ _ _ _ _ _ exit_val _ command; do
        if [ "$exit_val" != "0" ]; then
            # Extract the original RAW filename from the command string
            # The command will be like: convert_single_file "./IMG_0001.RAW"
            original_raw_file=$(echo "$command" | sed -E 's/convert_single_file "(.*)"/\1/')

            # Use original_raw_file to reconstruct the stderr log filename
            base_name=$(basename "$original_raw_file")
            stderr_file=".${base_name}.stderr"

            echo "Conversion failed or warned for: $original_raw_file" >> "$error_log"
            # If a stderr log exists for this file, append its content to the error_log
            if [ -f "$stderr_file" ]; then
                echo "--- Stderr for $original_raw_file ---" >> "$error_log"
                cat "$stderr_file" >> "$error_log"
                echo "-------------------------------------" >> "$error_log"
                rm "$stderr_file" # Clean up the stderr log
            fi
            echo 1 # Output 1 for each error/warning detected
        fi
    done | wc -l | tr -d '[:space:]')
    errors="$local_errors"
fi

if [ "$errors" -gt 0 ]; then
    echo "⚠️ $errors conversions failed or had warnings. See $error_log for details."
    rm to_convert.txt
    rm "$joblog"
    # Also clean up any .stderr files that might have been left over if parallel was interrupted
    find . -maxdepth 1 -name ".*.stderr" -delete
    exit 1 # Indicate script failure
else
    # Check if all files were processed (meaning convert_single_file returned 0 for all)
    if [ -f "$joblog" ]; then
        processed_files=$(($(wc -l <"$joblog") - 1))
    else
        processed_files=0
    fi
    [ "$processed_files" -lt 0 ] && processed_files=0

    if [ "$processed_files" -eq "$total" ]; then
        echo "✅ All files converted successfully."
    else
        # This case should ideally not happen if convert_single_file always returns 0 for success
        # and joblog correctly records all attempts. But as a safeguard:
        echo "❓ Only $processed_files out of $total files were processed completely. Check for issues."
        rm to_convert.txt
        rm "$joblog"
        find . -maxdepth 1 -name ".*.stderr" -delete
        exit 1 # Indicate script failure
    fi
fi

rm to_convert.txt
rm "$joblog"
# Ensure all .stderr files are cleaned up in case of an unexpected exit
find . -maxdepth 1 -name ".*.stderr" -delete
