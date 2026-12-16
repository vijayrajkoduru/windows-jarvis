//! Which open browser tab an address belongs in, pure. Opening an address
//! always makes a new tab, so the same page asked for twice was open twice.
//! `win/tabs.rs` reads the tabs and the address bar.

/// Without what browsers leave out of the address they show.
fn plain(address: &str) -> &str {
    let a = address.trim();
    let a = a
        .strip_prefix("https://")
        .or_else(|| a.strip_prefix("http://"))
        .unwrap_or(a);
    let a = a.strip_prefix("www.").unwrap_or(a);
    a.strip_suffix('/').unwrap_or(a)
}

fn host(address: &str) -> String {
    let a = plain(address);
    a.split(['/', '?', '#']).next().unwrap_or_default().to_lowercase()
}

/// Do both show the same page? The host in any case, the rest as it is.
pub fn same_page(a: &str, b: &str) -> bool {
    let rest = |s: &str| plain(s)[host(s).len()..].trim_start_matches('/').to_string();
    !host(a).is_empty() && host(a) == host(b) && rest(a) == rest(b)
}

/// Only the site itself: any page of it that is open will do.
pub fn is_home(address: &str) -> bool {
    plain(address).len() == host(address).len()
}

/// A site whose tabs are known by their title.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Site {
    pub host: String,
    /// How its tabs' titles end: "Tomato curry - YouTube".
    pub title: &'static str,
    /// Another page of the site takes the place of the one in the tab.
    /// Not where a half-written mail or message could be lost.
    pub replace: bool,
}

const SITES: &[(&str, &str, bool)] = &[
    ("youtube.com", "YouTube", true),
    ("studio.youtube.com", "YouTube Studio", false),
    ("web.whatsapp.com", "WhatsApp", false),
    ("mail.google.com", "Gmail", false),
    ("facebook.com", "Facebook", false),
    ("instagram.com", "Instagram", false),
    ("linkedin.com", "LinkedIn", false),
    ("netflix.com", "Netflix", false),
    ("chatgpt.com", "ChatGPT", false),
];

pub fn site(address: &str) -> Option<Site> {
    let host = host(address);
    let &(_, title, replace) = SITES.iter().find(|(h, ..)| *h == host)?;
    Some(Site { host, title, replace })
}

impl Site {
    /// Is a tab with this name one of the site's? Edge adds to the title
    /// ("- Memory usage - 303 MB"), sites put a count before it ("(3) WhatsApp").
    pub fn has_tab(&self, name: &str) -> bool {
        name.split(" - ").any(|part| {
            let part = part.trim();
            let part = match part.strip_prefix('(').and_then(|p| p.split_once(')')) {
                Some((count, rest)) if count.chars().all(|c| c.is_ascii_digit() || c == '+') => rest.trim(),
                _ => part,
            };
            part == self.title
        })
    }

    /// Is the page with this address one of the site's?
    pub fn has_page(&self, address: &str) -> bool {
        host(address) == self.host
    }
}

/// How many words of the tab's name the address has: the tab that shows
/// "Vijju Kitchen" is the one for a search for it.
pub fn words_shared(address: &str, name: &str) -> usize {
    let rest = plain(address)[host(address).len()..].to_lowercase();
    name.split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.chars().count() > 2 && rest.contains(&w.to_lowercase()))
        .count()
}

#[cfg(test)]
mod tests {
    use super::*;

    const SEARCH: &str = "https://www.youtube.com/results?search_query=Tomato+Curry";

    #[test]
    fn the_same_page_however_the_browser_shows_it() {
        for shown in [
            SEARCH,
            "youtube.com/results?search_query=Tomato+Curry",
            "www.YouTube.com/results?search_query=Tomato+Curry",
        ] {
            assert!(same_page(SEARCH, shown), "{shown}");
        }
        assert!(same_page("https://www.youtube.com/", "youtube.com"));
        for other in [
            "https://www.youtube.com/",
            "youtube.com/results?search_query=Tomato",
            "example.com/results?search_query=Tomato+Curry",
            "",
        ] {
            assert!(!same_page(SEARCH, other), "{other}");
        }
        assert!(!same_page("", ""), "an empty address bar is no page");
    }

    #[test]
    fn a_sites_tabs_by_their_names() {
        let tube = site(SEARCH).unwrap();
        assert!(tube.replace);
        for name in [
            "YouTube",
            "Tomato Curry - YouTube",
            "(12) Tomato Curry - YouTube - Memory usage - 303 MB",
            "(2) YouTube - Audio playing",
        ] {
            assert!(tube.has_tab(name), "{name}");
        }
        for name in ["Channel dashboard - YouTube Studio", "How YouTube works", "New tab", ""] {
            assert!(!tube.has_tab(name), "{name}");
        }
        let chat = site("https://web.whatsapp.com/").unwrap();
        assert!(chat.has_tab("(3) WhatsApp") && chat.has_tab("WhatsApp") && !chat.replace);
        assert!(tube.has_page("youtube.com/watch?v=abc") && !tube.has_page("studio.youtube.com"));
        assert_eq!(site("https://example.com/"), None);
    }

    #[test]
    fn home_and_the_best_tab() {
        assert!(is_home("https://www.youtube.com/") && is_home("https://web.whatsapp.com"));
        assert!(!is_home(SEARCH));
        assert_eq!(words_shared(SEARCH, "Tomato Curry - YouTube"), 2);
        assert_eq!(
            words_shared(SEARCH, "Fish fry - YouTube"),
            0,
            "the site itself does not count"
        );
    }
}
