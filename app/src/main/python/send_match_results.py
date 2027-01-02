#!/usr/bin/env python3
"""
Send Match Results via Email

Sends match results to all participants who have email addresses 
in the shadow shooter registry.

Usage:
    python3 send_match_results.py [match_id_or_name]
    
If no match specified, uses the most recent match.

Environment variables required:
    EMAIL_USER     - Your email address (sender)
    EMAIL_PASSWORD - Your email password or app-specific password
"""

import smtplib
import os
import sys
import time
import argparse
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from posse_scoring_db import PosseScoringDB

# --- Configuration ---
SENDER_EMAIL = os.environ.get('EMAIL_USER')
SENDER_PASSWORD = os.environ.get('EMAIL_PASSWORD')

# SMTP Server details (using Gmail as an example)
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587


def generate_summary_text(db, match_id):
    """Generate summary (overall standings only) for email body"""
    match = db.get_match(match_id)
    results = db.get_match_results(match_id)
    stages = db.get_match_stages(match_id)
    
    lines = []
    
    # Header
    lines.append("=" * 65)
    lines.append(f"  {match['match_name']}")
    lines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
    lines.append("=" * 65)
    lines.append("")
    
    # Overall standings
    lines.append("OVERALL STANDINGS")
    lines.append("-" * 65)
    lines.append(f"{'Rank':<5} {'Shooter':<22} {'Total':>9} {'Misses':>7} {'Proc':>5}")
    lines.append("-" * 65)
    
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:21]
        total = f"{r['match_total_time']:.2f}"
        lines.append(f"{rank:<5} {alias:<22} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
    
    lines.append("-" * 65)
    
    # Clean Shooters
    clean_shooters = []
    for r in results:
        if r['match_total_misses'] == 0 and r['match_total_penalties'] == 0:
            if not db.shooter_has_dq_or_dnf(match_id, r['shooter_id']):
                clean_shooters.append(r['alias'])
    
    if clean_shooters:
        lines.append("")
        lines.append("CLEAN SHOOTERS (No Misses or Penalties)")
        lines.append("-" * 40)
        for alias in clean_shooters:
            lines.append(f"  {alias}")
        lines.append(f"Total: {len(clean_shooters)} clean shooter(s)")
    
    lines.append("")
    lines.append("Full stage-by-stage results attached.")
    lines.append("")
    lines.append("Thank you for participating!")
    
    return '\n'.join(lines)


def generate_results_text(db, match_id):
    """Generate formatted text results for a match (full version with stages)"""
    match = db.get_match(match_id)
    results = db.get_match_results(match_id)
    stages = db.get_match_stages(match_id)
    
    lines = []
    
    # Header
    lines.append("=" * 78)
    lines.append(f"  {match['match_name']}")
    lines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
    lines.append("=" * 78)
    lines.append("")
    
    # Overall standings
    lines.append("OVERALL STANDINGS")
    lines.append("-" * 78)
    lines.append(f"{'Rank':<5} {'Shooter':<22} {'Posse':<6} {'Total':>9} {'Misses':>7} {'Proc':>5}")
    lines.append("-" * 78)
    
    for rank, r in enumerate(results, 1):
        alias = r['alias'][:21]
        total = f"{r['match_total_time']:.2f}"
        lines.append(f"{rank:<5} {alias:<22} {r['posse_number']:<6} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
    
    lines.append("")
    lines.append("")
    
    # Stage-by-stage breakdown
    lines.append("STAGE RESULTS")
    lines.append("-" * 78)
    
    for stage in stages:
        lines.append("")
        lines.append(f"Stage {stage['stage_number']}: {stage['stage_name'] or ''}")
        lines.append(f"{'Rank':<5} {'Shooter':<22} {'Raw':>8} {'M':>3} {'P':>3} {'B':>3} {'Total':>9}")
        lines.append("-" * 58)
        
        stage_results = db.get_stage_results(match_id, stage['stage_number'])
        
        for rank, sr in enumerate(stage_results, 1):
            score = db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
            if score:
                alias = sr['alias'][:21]
                
                if score.get('is_sdq'):
                    raw_str = "SDQ"
                elif score.get('is_dnf'):
                    raw_str = "DNF"
                else:
                    raw_str = f"{score['raw_time']:.2f}"
                
                total_str = f"{score['stage_total']:.2f}"
                
                lines.append(f"{rank:<5} {alias:<22} {raw_str:>8} {score['misses']:>3} {score['penalties']:>3} {score['bonus']:>3} {total_str:>9}")
    
    # Clean Shooters
    clean_shooters = []
    for r in results:
        if r['match_total_misses'] == 0 and r['match_total_penalties'] == 0:
            if not db.shooter_has_dq_or_dnf(match_id, r['shooter_id']):
                clean_shooters.append(r['alias'])
    
    if clean_shooters:
        lines.append("")
        lines.append("")
        lines.append("CLEAN SHOOTERS (No Misses or Penalties)")
        lines.append("-" * 40)
        for alias in clean_shooters:
            lines.append(f"  {alias}")
        lines.append(f"Total: {len(clean_shooters)} clean shooter(s)")
    
    lines.append("")
    lines.append("=" * 78)
    lines.append(f"  Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("=" * 78)
    
    return '\n'.join(lines)


def get_participant_emails(db, match_id):
    """Get email addresses for match participants from shadow registry"""
    roster = db.get_posse_roster(match_id, posse_number=None)
    
    recipients = []
    for r in roster:
        alias = r['alias']
        # Look up in shadow registry
        shadow = db.get_shadow_shooter_by_alias(alias)
        if shadow and shadow.get('email'):
            recipients.append((alias, shadow['email']))
    
    return recipients


def send_results_emails(match_id=None, dry_run=False):
    """Send match results to all participants with email addresses"""
    
    if not SENDER_EMAIL or not SENDER_PASSWORD:
        print("Error: EMAIL_USER or EMAIL_PASSWORD environment variables not set.")
        print("Set them with:")
        print("  export EMAIL_USER='your_email@gmail.com'")
        print("  export EMAIL_PASSWORD='your_app_password'")
        return False
    
    # Connect to database
    db = PosseScoringDB()
    
    # Get match
    if match_id:
        # Try as ID first, then as name
        try:
            mid = int(match_id)
            match = db.get_match(mid)
        except ValueError:
            match = db.get_match_by_name(match_id)
            if match:
                mid = match['match_id']
            else:
                print(f"Error: Match '{match_id}' not found.")
                db.close()
                return False
    else:
        # Get most recent match
        matches = db.list_matches()
        if not matches:
            print("Error: No matches found in database.")
            db.close()
            return False
        match = matches[0]  # Most recent
        mid = match['match_id']
    
    match = db.get_match(mid)
    print(f"Match: {match['match_name']} ({match['match_date']})")
    
    # Get recipients
    recipients = get_participant_emails(db, mid)
    
    if not recipients:
        print("No participants have email addresses in the shadow registry.")
        print("Use 'load_shadow_shooters' or 'edit_shooter' to add emails.")
        db.close()
        return False
    
    print(f"Found {len(recipients)} participants with email addresses:")
    for alias, email in recipients:
        print(f"  {alias}: {email}")
    
    # Generate results
    summary_text = generate_summary_text(db, mid)  # For email body
    results_text = generate_results_text(db, mid)  # For attachment
    
    # Prepare email content
    subject = f"Match Results: {match['match_name']}, {match['match_date']}"
    
    # Create attachment filename
    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
    attachment_name = f"{safe_name}_results.txt"
    
    if dry_run:
        print("\n--- DRY RUN (no emails will be sent) ---")
        print(f"Subject: {subject}")
        print(f"Attachment: {attachment_name}")
        print("\nEmail body (summary):")
        print(summary_text)
        print("\n--- Attachment preview (first 500 chars): ---")
        print(results_text[:500] + "...")
        db.close()
        return True
    
    # Confirm before sending
    confirm = input(f"\nSend results to {len(recipients)} recipients? (y/N) ")
    if confirm.lower() != 'y':
        print("Cancelled.")
        db.close()
        return False
    
    # Send emails
    try:
        print("\nConnecting to SMTP server...")
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.starttls()
        server.login(SENDER_EMAIL, SENDER_PASSWORD)
        print("Login successful.")
        
        sent_count = 0
        failed = []
        
        for alias, email in recipients:
            try:
                print(f"Sending to {alias} <{email}>...")
                
                # Create message with attachment
                msg = MIMEMultipart()
                msg['From'] = SENDER_EMAIL
                msg['To'] = email
                msg['Subject'] = subject
                
                # Body - summary with overall standings
                msg.attach(MIMEText(summary_text, 'plain'))
                
                # Attachment
                attachment = MIMEBase('text', 'plain')
                attachment.set_payload(results_text.encode('utf-8'))
                encoders.encode_base64(attachment)
                attachment.add_header(
                    'Content-Disposition',
                    f'attachment; filename="{attachment_name}"'
                )
                msg.attach(attachment)
                
                # Send
                server.send_message(msg)
                print(f"  Sent successfully.")
                sent_count += 1
                
                # Rate limiting
                time.sleep(2)
                
            except Exception as e:
                print(f"  Failed: {e}")
                failed.append((alias, email, str(e)))
        
        print(f"\nSent: {sent_count}/{len(recipients)}")
        if failed:
            print("Failed:")
            for alias, email, error in failed:
                print(f"  {alias} <{email}>: {error}")
        
    except smtplib.SMTPAuthenticationError as e:
        print("Gmail rejected the login. Use a 16-character Google App Password,")
        print("not your normal Gmail password (see docs/EMAIL_SETUP.md).")
        print(f"Details: {e}")
    except Exception as e:
        print(f"SMTP Error: {e}")
        db.close()
        return False
    finally:
        if 'server' in locals():
            server.quit()
            print("Server connection closed.")
    
    db.close()
    return True


def main():
    parser = argparse.ArgumentParser(
        description='Send match results to participants via email'
    )
    parser.add_argument(
        'match', 
        nargs='?',
        help='Match ID or name (defaults to most recent match)'
    )
    parser.add_argument(
        '--dry-run', '-n',
        action='store_true',
        help='Preview what would be sent without actually sending'
    )
    
    args = parser.parse_args()
    
    success = send_results_emails(args.match, dry_run=args.dry_run)
    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
