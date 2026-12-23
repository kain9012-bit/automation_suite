//! 설치본 내려받기: 교육청 홈페이지 첨부를 받는다.
//!
//! **첨부 주소에서 바로 받는다.** 글을 열면 그 글 조회수가 PC마다 1씩 오르므로, 바로 받기가
//! 막혔을 때(파일 대신 안내 화면이 올 때)만 아래 방법으로 글을 연다(1.6.5).
//!
//! 2026-12-02 홈페이지가 첨부 내려받기를 바꿨다. 첨부 주소(`/board/download.jbe`)는
//! 글을 열 때마다 새로 붙는 1회용 `token`과, 그 글을 연 접속의 쿠키(JSESSIONID)가
//! 같이 있어야 파일을 준다. 아니면 "다운로드 시간이 초과되었거나 현페이지는 다운로드
//! 1번만 유효합니다" 안내 화면(HTML)을 돌려준다.
//! 12-07에 다시 없어져 지금은 바로 받아진다. 또 생기면 사람이 브라우저에서 하듯 한다.
//! 1. 받기 직전에 그 첨부가 달린 글을 연다.
//! 2. 글에서 방금 token이 붙은 같은 첨부 링크를 찾는다.
//! 3. 글을 열 때 받은 쿠키를 그대로 실어 바로 받는다.
//!
//! 홈페이지가 아닌 주소(예: GitHub 릴리스)는 예전처럼 그 주소에서 바로 받는다.
//! 쿠키는 받은 곳(호스트)에만 다시 보낸다. 새 라이브러리 없이 reqwest 만 쓴다.

use reqwest::blocking::{Client, Response};
use reqwest::header::{CONTENT_TYPE, COOKIE, LOCATION, SET_COOKIE};
use reqwest::redirect::Policy;
use reqwest::Url;
use std::time::Duration;

const USER_AGENT: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JBEduON";
const MAX_REDIRECTS: usize = 10;

/// 쿠키를 기억하는 접속 하나. 넘어가기(리다이렉트)도 직접 따라가며 그 사이 쿠키를 모은다.
pub struct Session {
    client: Client,
    /// (호스트, 이름, 값)
    cookies: Vec<(String, String, String)>,
}

impl Session {
    pub fn new() -> Result<Self, String> {
        // 전체 시간에는 제한을 두지 않는다. 느린 학교 망에서 100MB를 받다가 중간에
        // 끊기면 안 된다. 대신 연결은 30초, 그 뒤로는 응답 머리와 읽기 한 번마다
        // 90초를 기다린다(reqwest blocking 의 timeout 은 read 호출마다 새로 잰다).
        let client = Client::builder()
            .connect_timeout(Duration::from_secs(30))
            .timeout(Duration::from_secs(90))
            .user_agent(USER_AGENT)
            .redirect(Policy::none())
            .build()
            .map_err(|error| format!("연결을 준비하지 못했습니다: {error}"))?;
        Ok(Self { client, cookies: Vec::new() })
    }

    fn cookie_header(&self, host: &str) -> String {
        self.cookies
            .iter()
            .filter(|(h, _, _)| h == host)
            .map(|(_, name, value)| format!("{name}={value}"))
            .collect::<Vec<_>>()
            .join("; ")
    }

    fn remember(&mut self, host: &str, set_cookie: &str) {
        let Some((name, value)) = cookie_pair(set_cookie) else { return };
        self.cookies.retain(|(h, n, _)| !(h == host && n == &name));
        if !cookie_is_removed(set_cookie, &value) {
            self.cookies.push((host.to_string(), name, value));
        }
    }

    /// GET 하고, 넘어가기를 따라가며 쿠키를 모은다. 마지막 응답과 그 주소를 돌려준다.
    pub fn get(&mut self, url: &Url) -> Result<(Response, Url), String> {
        let mut current = url.clone();
        for _ in 0..=MAX_REDIRECTS {
            let host = current.host_str().unwrap_or("").to_string();
            let mut request = self.client.get(current.clone());
            let cookie = self.cookie_header(&host);
            if !cookie.is_empty() {
                request = request.header(COOKIE, cookie);
            }
            let response = request.send().map_err(|error| format!("연결하지 못했습니다: {error}"))?;
            let set_cookies: Vec<String> = response
                .headers()
                .get_all(SET_COOKIE)
                .iter()
                .filter_map(|value| value.to_str().ok().map(str::to_string))
                .collect();
            for value in set_cookies {
                self.remember(&host, &value);
            }
            if response.status().is_redirection() {
                let next = response
                    .headers()
                    .get(LOCATION)
                    .and_then(|value| value.to_str().ok())
                    .and_then(|location| current.join(location).ok());
                if let Some(next) = next {
                    current = next;
                    continue;
                }
            }
            return Ok((response, current));
        }
        Err("주소가 너무 여러 번 넘어갑니다.".to_string())
    }
}

/// `이름=값; 속성...` 에서 이름과 값.
fn cookie_pair(set_cookie: &str) -> Option<(String, String)> {
    let first = set_cookie.split(';').next()?.trim();
    let (name, value) = first.split_once('=')?;
    let name = name.trim();
    if name.is_empty() {
        return None;
    }
    Some((name.to_string(), value.trim().to_string()))
}

/// 지우라는 쿠키(Max-Age=0 또는 값이 비었음)인지.
fn cookie_is_removed(set_cookie: &str, value: &str) -> bool {
    value.is_empty()
        || set_cookie
            .split(';')
            .skip(1)
            .any(|attr| attr.trim().eq_ignore_ascii_case("max-age=0"))
}

/// 교육청 홈페이지 게시판 첨부 주소인지.
pub fn is_board_attachment(url: &Url) -> bool {
    let host = url.host_str().unwrap_or("").to_ascii_lowercase();
    (host == "jbe.go.kr" || host.ends_with(".jbe.go.kr")) && url.path().ends_with("/download.jbe")
}

fn query_value(url: &Url, key: &str) -> Option<String> {
    url.query_pairs()
        .find(|(name, _)| name == key)
        .map(|(_, value)| value.to_string())
        .filter(|value| !value.is_empty())
}

/// 첨부 주소에서 그 첨부가 달린 글 주소를 만든다(게시판·메뉴·글 번호만 옮긴다).
pub fn board_page_for(attachment: &Url) -> Option<Url> {
    let board = query_value(attachment, "boardId")?;
    let menu = query_value(attachment, "menuCd")?;
    let post = query_value(attachment, "dataSid")?;
    let mut page = attachment.join("view.jbe").ok()?;
    page.set_query(None);
    page.query_pairs_mut()
        .append_pair("boardId", &board)
        .append_pair("menuCd", &menu)
        .append_pair("paging", "ok")
        .append_pair("startPage", "1")
        .append_pair("dataSid", &post);
    Some(page)
}

/// 게시글 HTML의 첨부 링크(주소, 파일 이름). 첨부는 `<a href="/board/download.jbe?..." title="이름.zip">` 모양이다.
fn attachment_links(html: &str) -> Vec<(String, String)> {
    let mut links = Vec::new();
    let mut rest = html;
    while let Some(at) = rest.find("href=\"") {
        let after = &rest[at + 6..];
        let Some(quote) = after.find('"') else { break };
        let href = &after[..quote];
        let tail = &after[quote..];
        if href.contains("download.jbe") {
            let tag = &tail[..tail.find('>').unwrap_or(0)];
            let name = tag
                .find("title=\"")
                .and_then(|at| {
                    let value = &tag[at + 7..];
                    value.find('"').map(|end| value[..end].to_string())
                })
                .unwrap_or_default();
            links.push((href.replace("&amp;", "&"), name.replace("&amp;", "&")));
        }
        rest = tail;
    }
    links
}

/// 글에서 받을 첨부를 고른다. 같은 파일 번호(fileSid)가 있으면 그것, 없으면 하나뿐인 ZIP.
/// 파일을 다시 올려 번호가 바뀌어도 ZIP이 하나면 받을 수 있다.
pub fn find_attachment(html: &str, page: &Url, file_sid: Option<&str>) -> Result<Url, String> {
    let links: Vec<Url> = attachment_links(html)
        .into_iter()
        .filter_map(|(href, name)| page.join(&href).ok().map(|url| (url, name)))
        .filter(|(url, name)| {
            name.to_lowercase().ends_with(".zip")
                || file_sid.is_some_and(|sid| query_value(url, "fileSid").as_deref() == Some(sid))
        })
        .map(|(url, _)| url)
        .collect();
    if let Some(sid) = file_sid {
        if let Some(found) = links.iter().find(|url| query_value(url, "fileSid").as_deref() == Some(sid)) {
            return Ok(found.clone());
        }
    }
    match links.len() {
        0 => Err("게시글에서 설치본 첨부(ZIP)를 찾지 못했습니다.".to_string()),
        1 => Ok(links[0].clone()),
        _ => Err("게시글에 ZIP 첨부가 여러 개라 무엇을 받을지 모릅니다.".to_string()),
    }
}

/// 파일 대신 화면(HTML)이 왔는지.
fn is_html(response: &Response) -> bool {
    response
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| value.to_ascii_lowercase().starts_with("text/html"))
}

/// 설치본 응답을 연다. 적힌 주소에서 바로 받고, 홈페이지가 막았을 때만 글을 열어 받는다.
pub fn open_installer(session: &mut Session, download: &str) -> Result<Response, String> {
    let url = Url::parse(download.trim()).map_err(|_| format!("받을 주소가 올바르지 않습니다: {download}"))?;
    let page = if is_board_attachment(&url) { board_page_for(&url) } else { None };
    open_from(session, &url, page.as_ref())
}

/// page 는 바로 받기가 막혔을 때 열어 볼 글. 글을 열면 조회수가 오르므로 먼저 열지 않는다.
fn open_from(session: &mut Session, url: &Url, page: Option<&Url>) -> Result<Response, String> {
    let (mut response, _) = session.get(url).map_err(|error| format!("설치본을 받지 못했습니다: {error}"))?;

    if let Some(page) = page.filter(|_| !response.status().is_success() || is_html(&response)) {
        let (page_response, page_url) = session
            .get(page)
            .map_err(|error| format!("게시글을 열지 못했습니다: {error}"))?;
        if !page_response.status().is_success() {
            return Err(format!("게시글을 열지 못했습니다: {}", page_response.status()));
        }
        let html = page_response
            .text()
            .map_err(|error| format!("게시글을 읽지 못했습니다: {error}"))?;
        let link = find_attachment(&html, &page_url, query_value(url, "fileSid").as_deref())?;
        response = session.get(&link).map_err(|error| format!("설치본을 받지 못했습니다: {error}"))?.0;
    }

    if !response.status().is_success() {
        return Err(format!("설치본을 받지 못했습니다: {}", response.status()));
    }
    // 홈페이지가 파일 대신 안내 화면을 보내면 여기서 알린다(ZIP을 열다 실패하는 것보다 알기 쉽다).
    if is_html(&response) {
        return Err("홈페이지가 설치본 대신 안내 화면을 보냈습니다. 게시글에서 직접 받아 설치해 주세요.".to_string());
    }
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ATTACH: &str = "https://www.jbe.go.kr/board/download.jbe?boardId=BBS_0000649&menuCd=DOM_000000106011002001&paging=ok&startPage=1&dataSid=1162415&command=update&fileSid=743607";

    #[test]
    fn board_attachment_is_recognized_only_on_jbe() {
        assert!(is_board_attachment(&Url::parse(ATTACH).unwrap()));
        let github = "https://github.com/kain9012-bit/automation_suite/releases/download/dl-1.5.9/JBupmuON_1.5.9_x64-setup.zip?download.jbe";
        assert!(!is_board_attachment(&Url::parse(github).unwrap()), "GitHub 주소는 바로 받음");
        assert!(!is_board_attachment(&Url::parse("https://www.jbe.go.kr/board/view.jbe?dataSid=1").unwrap()));
    }

    #[test]
    fn page_url_is_made_from_attachment() {
        let page = board_page_for(&Url::parse(ATTACH).unwrap()).unwrap();
        assert_eq!(
            page.as_str(),
            "https://www.jbe.go.kr/board/view.jbe?boardId=BBS_0000649&menuCd=DOM_000000106011002001&paging=ok&startPage=1&dataSid=1162415"
        );
        assert!(board_page_for(&Url::parse("https://www.jbe.go.kr/board/download.jbe?fileSid=1").unwrap()).is_none());
    }

    #[test]
    fn attachment_with_same_file_number_is_chosen() {
        let page = board_page_for(&Url::parse(ATTACH).unwrap()).unwrap();
        let html = r#"<p class="bbs_filedown">
<a href="/board/download.jbe?boardId=B&amp;dataSid=1&amp;fileSid=700000&amp;token=aaa" title="옛것.zip" class="ico_file">옛것</a>
<a href="/board/download.jbe?boardId=B&amp;dataSid=1&amp;fileSid=743607&amp;token=bbb" title="JB업무ON_1.5.9_x64-setup.zip" class="ico_file">새것</a></p>"#;
        let found = find_attachment(html, &page, Some("743607")).unwrap();
        assert_eq!(found.as_str(), "https://www.jbe.go.kr/board/download.jbe?boardId=B&dataSid=1&fileSid=743607&token=bbb");
        assert!(find_attachment(html, &page, Some("1")).is_err(), "번호가 없고 ZIP이 둘이면 고르지 않음");
    }

    #[test]
    fn single_zip_is_chosen_when_file_number_changed() {
        let page = Url::parse("https://www.jbe.go.kr/board/view.jbe?dataSid=1").unwrap();
        let html = r#"<a href="/board/view.jbe?x=1">글</a><a href="/board/download.jbe?fileSid=9&amp;token=t" title="a.zip">a</a>"#;
        assert_eq!(find_attachment(html, &page, Some("1")).unwrap().as_str(), "https://www.jbe.go.kr/board/download.jbe?fileSid=9&token=t");
        assert!(find_attachment("<p>첨부 없음</p>", &page, None).is_err());
    }

    #[test]
    fn cookies_are_kept_per_host_and_removed_when_told() {
        let mut session = Session::new().unwrap();
        session.remember("www.jbe.go.kr", "JSESSIONID=abc.def==; Domain=.www.jbe.go.kr; Path=/; Secure; HttpOnly");
        session.remember("www.jbe.go.kr", "WMONID=xyz; Expires=Thu, 02-Dec-2027 21:30:51 GMT; Path=/");
        session.remember("www.jbe.go.kr", "RFC3_SessionKey=null; Max-Age=0; Path=/");
        assert_eq!(session.cookie_header("www.jbe.go.kr"), "JSESSIONID=abc.def==; WMONID=xyz");
        assert_eq!(session.cookie_header("github.com"), "", "다른 곳에는 보내지 않음");
        session.remember("www.jbe.go.kr", "JSESSIONID=new; Path=/");
        assert_eq!(session.cookie_header("www.jbe.go.kr"), "WMONID=xyz; JSESSIONID=new");
    }
    /// 가짜 홈페이지. need_token 이면 글을 연 접속(쿠키)과 token 이 있어야 파일을 준다. 받은 요청을 돌려준다.
    fn fake_board(need_token: bool) -> (Url, std::sync::Arc<std::sync::Mutex<Vec<String>>>) {
        use std::io::{BufRead, BufReader, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = Url::parse(&format!("http://{}/board/", listener.local_addr().unwrap())).unwrap();
        let seen = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let log = seen.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                let mut head = String::new();
                for line in BufReader::new(stream.try_clone().unwrap()).lines() {
                    let line = line.unwrap();
                    if line.is_empty() {
                        break;
                    }
                    head.push_str(&line);
                    head.push('\n');
                }
                let path = head.split_whitespace().nth(1).unwrap_or("").to_string();
                log.lock().unwrap().push(path.clone());
                let (kind, cookie, body) = if path.contains("view.jbe") {
                    ("text/html", "Set-Cookie: JSESSIONID=s1; Path=/\r\n", r#"<a href="/board/download.jbe?fileSid=7&amp;token=t1" title="a.zip">a</a>"#)
                } else if !path.contains("fileSid=7") || (need_token && !(path.contains("token=t1") && head.contains("JSESSIONID=s1"))) {
                    ("text/html; charset=UTF-8", "", "<script>alert('1번만 유효합니다')</script>")
                } else {
                    ("application/octet-stream", "", "PK-file")
                };
                let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\n{cookie}Content-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            }
        });
        (base, seen)
    }

    fn fetch(need_token: bool, file: &str, with_page: bool) -> (Result<String, String>, usize) {
        let (base, seen) = fake_board(need_token);
        let page = base.join("view.jbe?dataSid=1").unwrap();
        let got = open_from(&mut Session::new().unwrap(), &base.join(file).unwrap(), with_page.then_some(&page)).map(|r| r.text().unwrap());
        let views = seen.lock().unwrap().iter().filter(|path| path.contains("view.jbe")).count();
        (got, views)
    }

    #[test]
    fn post_is_not_opened_when_direct_download_works() {
        assert_eq!(fetch(false, "download.jbe?fileSid=7", true), (Ok("PK-file".to_string()), 0));
    }

    #[test]
    fn post_is_opened_once_when_token_is_required_or_file_was_replaced() {
        assert_eq!(fetch(true, "download.jbe?fileSid=7", true), (Ok("PK-file".to_string()), 1));
        assert_eq!(fetch(false, "download.jbe?fileSid=3", true), (Ok("PK-file".to_string()), 1), "번호가 바뀐 첨부");
    }

    #[test]
    fn html_without_post_is_an_error() {
        let (got, views) = fetch(true, "download.jbe?fileSid=7", false);
        assert!(got.unwrap_err().contains("안내 화면"));
        assert_eq!(views, 0);
    }
}
