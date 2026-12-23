import Darwin
import Foundation

// Spawn Python so this signed app remains the TCC-responsible process; do not exec.
let process = Process()
process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
process.arguments = [NSHomeDirectory() + "/bin/calibre-books-sync"] + CommandLine.arguments.dropFirst()
process.standardOutput = FileHandle.standardOutput
process.standardError = FileHandle.standardError

do {
    try process.run()
    process.waitUntilExit()
    exit(process.terminationStatus)
} catch {
    fputs("Failed to launch /usr/bin/python3: \(error)\n", stderr)
    exit(1)
}
