import Foundation

/// One search hit: what the answerer sees and the domain the spoken answer names (ADR-021).
public struct WebResult: Sendable, Equatable {
    public let title: String
    public let url: URL
    public let snippet: String
    public var domain: String {
        let h = url.host() ?? ""
        return h.hasPrefix("www.") ? String(h.dropFirst(4)) : h
    }

    public init(title: String, url: URL, snippet: String) {
        (self.title, self.url, self.snippet) = (title, url, snippet)
    }
}

public protocol WebSearching: Sendable {
    func search(_ query: String) async throws -> [WebResult]
}

/// Brave Search Web Search API from the phone (ADR-021). Sends the query text and nothing else; the host is
/// reachable only while EgressGuard has web search switched on. Results live in memory for one answer.
public struct BraveSearch: WebSearching {
    public static let host = "api.search.brave.com"
    let key: @Sendable () -> String?
    let egress: EgressGuard
    let configuration: URLSessionConfiguration

    public init(
        key: @escaping @Sendable () -> String?, egress: EgressGuard = .shared,
        configuration: URLSessionConfiguration = .ephemeral
    ) {
        (self.key, self.egress, self.configuration) = (key, egress, configuration)
    }

    struct Response: Decodable {
        struct Web: Decodable { let results: [Item] }
        struct Item: Decodable { let title: String, url: String, description: String? }
        let web: Web?
    }

    public func search(_ query: String) async throws -> [WebResult] {
        guard let key = key(), !key.isEmpty else {
            throw EarError.model("Add your Brave Search key in Settings first.")
        }
        var c = URLComponents(string: "https://api.search.brave.com/res/v1/web/search")!
        c.queryItems = [URLQueryItem(name: "q", value: query), URLQueryItem(name: "count", value: "3")]
        var req = URLRequest(url: c.url!, timeoutInterval: 8)
        req.setValue(key, forHTTPHeaderField: "X-Subscription-Token")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let session = try egress.session(for: req.url!, configuration: configuration)
        defer { session.finishTasksAndInvalidate() }
        let (data, response) = try await session.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if status == 401 || status == 403 { throw EarError.model("Brave refused the key. Check it in Settings.") }
        guard status == 200 else { throw EarError.model("The search service answered \(status).") }
        let items = try JSONDecoder().decode(Response.self, from: data).web?.results ?? []
        return items.prefix(3).compactMap { i in
            URL(string: i.url).map { WebResult(title: i.title, url: $0, snippet: Self.plain(i.description ?? "")) }
        }
    }

    /// Brave marks matches with <strong>; the answerer gets plain text.
    static func plain(_ html: String) -> String {
        html.replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
            .replacingOccurrences(of: "&amp;", with: "&").replacingOccurrences(of: "&#x27;", with: "'")
            .replacingOccurrences(of: "&quot;", with: "\"")
    }
}

/// Tavily Search API from the phone (ADR-021 amended: free plan of 1,000 searches a month, no card). Asks for the
/// raw results only (`include_answer: false`); the phone's own model writes the answer.
public struct TavilySearch: WebSearching {
    public static let host = "api.tavily.com"
    let key: @Sendable () -> String?
    let egress: EgressGuard
    let configuration: URLSessionConfiguration

    public init(
        key: @escaping @Sendable () -> String?, egress: EgressGuard = .shared,
        configuration: URLSessionConfiguration = .ephemeral
    ) {
        (self.key, self.egress, self.configuration) = (key, egress, configuration)
    }

    struct Response: Decodable {
        struct Item: Decodable { let title: String, url: String, content: String? }
        let results: [Item]
    }

    public func search(_ query: String) async throws -> [WebResult] {
        guard let key = key(), !key.isEmpty else {
            throw EarError.model("Add your search key in Settings first.")
        }
        var req = URLRequest(url: URL(string: "https://api.tavily.com/search")!, timeoutInterval: 8)
        req.httpMethod = "POST"
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "query": query, "max_results": 3, "search_depth": "basic", "include_answer": false,
        ])
        let session = try egress.session(for: req.url!, configuration: configuration)
        defer { session.finishTasksAndInvalidate() }
        let (data, response) = try await session.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if status == 401 || status == 403 { throw EarError.model("Tavily refused the key. Check it in Settings.") }
        if status == 429 || status == 432 { throw EarError.model("The search key has used up its monthly searches.") }
        guard status == 200 else { throw EarError.model("The search service answered \(status).") }
        return try JSONDecoder().decode(Response.self, from: data).results.prefix(3).compactMap { i in
            URL(string: i.url).map { WebResult(title: i.title, url: $0, snippet: i.content ?? "") }
        }
    }
}

public enum WebSearch {
    /// The service a pasted key belongs to: Tavily keys start with "tvly-", anything else is tried as Brave.
    public static func forKey(_ key: String, egress: EgressGuard = .shared) -> any WebSearching {
        key.hasPrefix("tvly-")
            ? TavilySearch(key: { key }, egress: egress) : BraveSearch(key: { key }, egress: egress)
    }
}
