-- Which spend alerts went out, so each percentage is emailed once a month.

CREATE TABLE IF NOT EXISTS spend_alerts (
    month TEXT NOT NULL,       -- "2027-01"
    percentage INTEGER NOT NULL,
    sent_at TIMESTAMP NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (month, percentage)
);
