//! Fetch occurrences without pulling into renCal's editable .ics directory.
//! The output goes to a private pipe. Never print a provider error or a URL
//! to the journal.
use caldir_core::{
    Caldir, Connection, DateRange, Event, ParticipationStatus, Status, expand_in_range,
};
use chrono::{Duration, Utc};
use serde_json::{Value, json};
use std::{collections::BTreeMap, env, process::ExitCode};
use tokio::{task::JoinSet, time::timeout};

fn occurrence(event: &Event, email: &str) -> Option<Value> {
    if event.start.is_date() || event.status == Status::Cancelled {
        return None;
    }
    let rank = if event.is_organizer(email) {
        0
    } else {
        match event.attendee_status(email) {
            Some(ParticipationStatus::Declined) => return None,
            Some(ParticipationStatus::Accepted) => 0,
            Some(ParticipationStatus::Tentative) => 1,
            Some(ParticipationStatus::NeedsAction) | None => 2,
        }
    };
    Some(json!({
        "id": event.event_instance_id().to_string(),
        "start": event.start.to_utc().timestamp(),
        "end": event.end.as_ref()?.to_utc().timestamp(),
        "title": event.summary,
        "rank": rank,
        "conference": event.x_property("X-GOOGLE-CONFERENCE"),
        "fields": [&event.url, &event.location, &event.description],
    }))
}

async fn fetch_account(email: String, connections: Vec<Connection>) -> Vec<Value> {
    // Keep token refreshes for one account sequential. A stalled account
    // cannot hold up the others past the refresh deadline.
    let budget = std::time::Duration::from_secs(90) / connections.len() as u32;
    // A rolling window covers midnight, DST and calls already in progress.
    // Restrict the bar to the local day when rendering, even between refreshes.
    let from = Utc::now() - Duration::hours(1);
    let to = from + Duration::hours(28);
    let range = DateRange {
        from: Some(from),
        to: Some(to),
    };
    let mut calendars = Vec::new();
    for connection in connections {
        let slug = connection.local().slug();
        let result = timeout(budget, connection.remote().list_events(&range)).await;
        let Ok(Ok(events)) = result else {
            calendars.push(json!({"slug": slug, "events": null}));
            continue;
        };
        // Expand separately to keep overrides and RSVPs scoped to their account.
        let instances = expand_in_range(events.iter().map(|e| e.event().clone()), from, to);
        let calls: Vec<_> = instances
            .iter()
            .filter_map(|event| occurrence(event, &email))
            .collect();
        calendars.push(json!({"slug": slug, "checked": Utc::now().timestamp(), "events": calls}));
    }
    calendars
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let Ok(mut caldir) = Caldir::load() else {
        return ExitCode::FAILURE;
    };
    caldir.set_provider_timeout(std::time::Duration::from_secs(20));
    let args: Vec<_> = env::args().skip(1).collect();
    let mut calendars = Vec::new();
    let mut failed = 0;
    let mut accounts = BTreeMap::<String, Vec<Connection>>::new();
    for connection in caldir.connections() {
        let Ok(connection) = connection else {
            failed += 1;
            continue;
        };
        let calendar = connection.local();
        let Some(slug) = calendar.slug() else {
            failed += 1;
            continue;
        };
        // Only the explicit setup action writes the default calendar setting.
        if !args.is_empty() {
            if args[0] == "personal"
                && args.get(1).is_some_and(|s| s == slug)
                && !calendar.is_read_only()
            {
                let mut config = caldir.config().clone();
                config.set_default_calendar_slug(Some(slug.to_owned()));
                return match caldir.save_config(config) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(_) => ExitCode::FAILURE,
                };
            }
            calendars.push(json!({
                "slug": slug, "name": calendar.name(), "account": calendar.remote_email(),
                "writable": !calendar.is_read_only(),
            }));
            continue;
        }
        let email = calendar.remote_email().unwrap_or("").to_owned();
        accounts.entry(email).or_default().push(connection);
    }
    if !args.is_empty() && args[0] != "calendars" {
        return ExitCode::FAILURE;
    }
    let mut tasks = JoinSet::new();
    for (email, connections) in accounts {
        tasks.spawn(fetch_account(email, connections));
    }
    while let Some(result) = tasks.join_next().await {
        match result {
            Ok(batch) => calendars.extend(batch),
            Err(_) => failed += 1,
        }
    }
    println!("{}", json!({"calendars": calendars, "failed": failed}));
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;
    use caldir_core::{Attendee, EventTime, Recurrence};

    #[test]
    fn recurring_calls_have_distinct_ids_and_skip_exceptions() {
        let start = Utc::now();
        let mut event = Event::new("Daily", EventTime::DateTimeUtc(start));
        event.end = Some(EventTime::DateTimeUtc(start + Duration::minutes(30)));
        let mut rule = Recurrence::new("FREQ=DAILY;COUNT=3");
        rule.exdates
            .push(EventTime::DateTimeUtc(start + Duration::days(1)));
        event.recurrence = Some(rule);
        let instances = expand_in_range(
            [event],
            start - Duration::hours(1),
            start + Duration::days(3),
        );
        assert_eq!(instances.len(), 2);
        assert_ne!(
            instances[0].event_instance_id(),
            instances[1].event_instance_id()
        );
        assert_eq!(
            instances[1].start.to_utc() - instances[0].start.to_utc(),
            Duration::days(2)
        );
    }

    #[test]
    fn response_belongs_to_the_calendar_account() {
        let start = Utc::now();
        let mut event = Event::new("Review", EventTime::DateTimeUtc(start));
        event.end = Some(EventTime::DateTimeUtc(start + Duration::minutes(30)));
        for (email, status) in [
            ("home@example.org", ParticipationStatus::Declined),
            ("work@example.org", ParticipationStatus::Accepted),
            ("other@example.org", ParticipationStatus::Tentative),
        ] {
            let mut attendee = Attendee::new(email);
            attendee.status = Some(status);
            event.attendees.push(attendee);
        }
        assert!(occurrence(&event, "home@example.org").is_none());
        assert_eq!(occurrence(&event, "work@example.org").unwrap()["rank"], 0);
        assert_eq!(occurrence(&event, "other@example.org").unwrap()["rank"], 1);
        assert_eq!(occurrence(&event, "shared@example.org").unwrap()["rank"], 2);
        event.status = Status::Cancelled;
        assert!(occurrence(&event, "work@example.org").is_none());
        event.status = Status::Confirmed;
        event.start = EventTime::Date(start.date_naive());
        assert!(occurrence(&event, "work@example.org").is_none());
    }
}
