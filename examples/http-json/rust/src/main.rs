use serde_json::{json, Value};
use std::{env, time::Duration};
use tiny_http::{Header, Method, Request, Response, Server, StatusCode};

fn transform(request: &mut Request, next: &str) -> Result<Value, Box<dyn std::error::Error>> {
    let mut data: Value = serde_json::from_reader(request.as_reader())?;
    let value = data["value"].as_i64().ok_or("missing integer value")?;
    data["visited"]
        .as_array_mut()
        .ok_or("missing visited list")?
        .push(json!("rust"));
    data["value"] = json!(value * 3);
    if next.is_empty() {
        return Ok(data);
    }
    let response = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(3))
        .build()
        .post(next)
        .send_json(data)?;
    Ok(response.into_json()?)
}

fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let server = Server::http(format!("127.0.0.1:{}", env::var("PORT")?))?;
    let next = env::var("NEXT_URL").unwrap_or_default();
    for mut request in server.incoming_requests() {
        if request.method() == &Method::Get && request.url() == "/health" {
            request.respond(Response::empty(StatusCode(204)))?;
        } else if request.method() == &Method::Post && request.url() == "/transform" {
            let (status, body) = match transform(&mut request, &next) {
                Ok(data) => (200, data.to_string()),
                Err(error) => (502, json!({"error": error.to_string()}).to_string()),
            };
            request.respond(
                Response::from_string(body)
                    .with_status_code(StatusCode(status))
                    .with_header(Header::from_bytes("Content-Type", "application/json").unwrap()),
            )?;
        } else {
            request.respond(Response::empty(StatusCode(404)))?;
        }
    }
    Ok(())
}
