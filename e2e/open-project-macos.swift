// Deliver an Open Documents event only to the workflow's own Electron PID.
// No registration or system-wide changes to file associations are needed.
import Foundation

guard CommandLine.arguments.count == 3,
      let pid = Int32(CommandLine.arguments[1]), pid > 0 else {
    fatalError("Expected the test application PID and an existing project")
}
let file = URL(fileURLWithPath: CommandLine.arguments[2])
guard file.pathExtension == "srproj", FileManager.default.fileExists(atPath: file.path) else {
    fatalError("Expected a saved project file")
}

let event = NSAppleEventDescriptor(
    eventClass: kCoreEventClass, eventID: kAEOpenDocuments,
    targetDescriptor: NSAppleEventDescriptor(processIdentifier: pid),
    returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
let documents = NSAppleEventDescriptor.list()
documents.insert(NSAppleEventDescriptor(fileURL: file), at: 1)
event.setParam(documents, forKeyword: keyDirectObject)
_ = try event.sendEvent(options: [.noReply, .neverInteract], timeout: 10)
