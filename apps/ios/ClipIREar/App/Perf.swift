import EarTTSKokoro
import Foundation
import os

/// Signpost intervals for PerformanceUITests: from the menu tap until the screen has appeared with its content.
@MainActor
enum Perf {
    static let signposter = OSSignposter(subsystem: "org.example.clipir-ear", category: "perf")
    private static var open: (name: StaticString, state: OSSignpostIntervalState)?

    static func beginOpen(_ name: StaticString) { open = (name, signposter.beginInterval(name)) }

    static func endOpen(_ name: StaticString) {
        guard let o = open, o.name.description == name.description else { return }
        signposter.endInterval(name, o.state)
        open = nil
    }
}

/// `-earMemLog YES`: twice a second, the app's footprint (what jetsam counts), the headroom iOS still allows and
/// MLX's GPU memory, appended to Documents/memlog.csv with what the app is doing. For finding memory peaks on the
/// iPhone during a scripted run (ADR-020: Kokoro's peak per sentence).
@MainActor
enum MemLog {
    static func start(phase: @escaping @MainActor () -> String) {
        guard UserDefaults.standard.bool(forKey: "earMemLog") else { return }
        let url = URL.documentsDirectory.appendingPathComponent("memlog.csv")
        try? "t,footprint_mb,available_mb,mlx_active_mb,mlx_cache_mb,mlx_peak_mb,phase\n".write(
            to: url, atomically: true, encoding: .utf8)
        guard let h = try? FileHandle(forWritingTo: url) else { return }
        let t0 = Date()
        Task {
            while true {
                // MLX aborts in the simulator
                let m = AppModel.kokoroAllowedHere ? KokoroSpeaker.mlxMemory : (active: 0, cache: 0, peak: 0)
                let mb = { (b: Int) in String(format: "%.0f", Double(b) / 1_048_576) }
                let line = [
                    String(format: "%.1f", Date().timeIntervalSince(t0)), mb(footprint()),
                    mb(os_proc_available_memory()), mb(m.active), mb(m.cache), mb(m.peak), phase(),
                ].joined(separator: ",")
                h.seekToEndOfFile()
                h.write(Data((line + "\n").utf8))
                try? await Task.sleep(for: .milliseconds(500))
            }
        }
    }

    /// phys_footprint: the number jetsam compares with the app's limit.
    static func footprint() -> Int {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let r = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(task_self_trap(), task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        return r == KERN_SUCCESS ? Int(info.phys_footprint) : 0
    }
}
