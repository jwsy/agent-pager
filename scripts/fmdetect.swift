// fmdetect — classify a terminal capture with Apple's on-device model
// (FoundationModels / Apple Intelligence). Reads the terminal text on stdin and
// prints ONE JSON object on stdout. It is an OBSERVER: it never sends input and
// never acts — it only describes whether the agent is waiting and any choices.
//
// Exit codes: 0 = JSON produced; 2 = model unavailable (e.g. Apple Intelligence
// off); 1 = runtime error. Callers treat any non-zero exit as "no result" and
// fall back to the deterministic heuristics.
//
// Build (Command Line Tools are enough — no full Xcode needed):
//   xcrun -sdk macosx swiftc -O scripts/fmdetect.swift -o ~/.agent-pager/fmdetect
// Requires macOS 26+ on Apple silicon with Apple Intelligence enabled
// (System Settings → Apple Intelligence & Siri).
import Foundation
import FoundationModels

let input = String(data: FileHandle.standardInput.readDataToEndOfFile(), encoding: .utf8) ?? ""

func emit(_ code: Int32, _ obj: [String: Any]) -> Never {
    if let d = try? JSONSerialization.data(withJSONObject: obj) {
        FileHandle.standardOutput.write(d)
    }
    exit(code)
}

guard #available(macOS 26.0, *) else { emit(2, ["available": false, "reason": "os_too_old"]) }

switch SystemLanguageModel.default.availability {
case .available: break
case .unavailable(let reason): emit(2, ["available": false, "reason": "\(reason)"])
@unknown default: emit(2, ["available": false, "reason": "unknown"])
}

let instructions = """
You observe a terminal running an interactive coding agent. Decide whether the \
agent is waiting for human input. Do not answer the question yourself; do not \
invent choices. Return ONLY a JSON object with keys: waiting (bool), summary \
(string, one sentence), question (string), type (one of \
"multiple_choice","yes_no","free_text","keypress","unknown"), choices (array of \
{"input":string,"label":string}), confidence (number 0..1). For a numbered menu, \
each choice input is its number; for yes/no use "y"/"n".
"""

do {
    let session = LanguageModelSession(instructions: instructions)
    let resp = try await session.respond(to: "Terminal output:\n---\n\(input)\n---")
    print(resp.content)
} catch {
    emit(1, ["available": true, "error": "\(error)"])
}
