#!/usr/bin/env python3
"""
Posse Match Scoring - Command Line Interface
Supports both direct Bash commands and interactive shell mode.
"""

import argparse
import cmd
import os
import shutil
import json
import sys
from datetime import datetime
from posse_scoring_db import PosseScoringDB, sanitizeSeedConnection, isValidMatchPin
import scoring_rules
import backup

# Enable tab completion on Windows (cmd module relies on readline, which is
# not part of the Windows stdlib). pyreadline3 provides a drop-in replacement.
if sys.platform.startswith('win'):
    try:
        import pyreadline3  # noqa: F401  (importing registers readline)
    except ImportError:
        try:
            import pyreadline  # noqa: F401  (older fallback)
        except ImportError:
            pass
    # Python 3.13+ cmd module accesses readline.backend; pyreadline3 doesn't
    # provide it, so patch a sane default to avoid AttributeError in cmdloop().
    try:
        import readline as _readline
        if not hasattr(_readline, 'backend'):
            _readline.backend = 'readline'
    except ImportError:
        pass

class PosseScoringShell(cmd.Cmd):
    """Interactive command line interface for Posse Score"""
    
    intro = 'Posse Match Scoring System. Type help or ? to list commands.\n'
    prompt = '(score) '
    
    def __init__(self, db=None):
        super().__init__()
        self.db = db if db else PosseScoringDB()
        self.auto_decimal = True
        self.auto_advance = True
        # Load navigation state from database
        nav = self.db.getNavState()
        self.current_match_id = nav['match_id']
        self.current_stage = nav['stage']
        self.current_posse = nav['posse']
        self.current_shooter_id = nav['shooter_id']
        self.current_shooter_alias = nav['shooter_alias']
        # Start the live-sync drain worker if this device is a slave.
        # start_worker() is a no-op unless live_sync_mode == 'slave' and
        # guards against a second start, so this is safe to call always.
        try:
            import tablet_sync
            tablet_sync.start_worker(lambda: self.db, interval=10)
        except Exception:
            pass

    def do_auto_decimal(self, arg):
        """
        Toggle or set auto-decimal insertion for raw scores.
        Usage: auto_decimal [on|off]
        When ON, entering '2532' becomes '25.32'.
        """
        if not arg:
             print(f"Auto-decimal is {'ON' if self.auto_decimal else 'OFF'}")
             return
             
        mode = arg.lower().strip()
        if mode in ['on', 'true', '1', 'yes']:
            self.auto_decimal = True
            print("Auto-decimal enabled (e.g. 2532 -> 25.32)")
        elif mode in ['off', 'false', '0', 'no']:
            self.auto_decimal = False
            print("Auto-decimal disabled")
        else:
            print("Usage: auto_decimal [on|off]")

    def do_auto_advance(self, arg):
        """
        Toggle or set auto-advance to next unscored shooter after scoring.
        Usage: auto_advance [on|off]
        When ON, after entering a score, automatically selects the next unscored shooter.
        """
        if not arg:
             print(f"Auto-advance is {'ON' if self.auto_advance else 'OFF'}")
             return
             
        mode = arg.lower().strip()
        if mode in ['on', 'true', '1', 'yes']:
            self.auto_advance = True
            print("Auto-advance enabled (automatically select next unscored shooter after scoring)")
        elif mode in ['off', 'false', '0', 'no']:
            self.auto_advance = False
            print("Auto-advance disabled")
        else:
            print("Usage: auto_advance [on|off]")

    def _sync_nav_to_db(self):
        """Persist navigation state to database for local web session sync"""
        self.db.setNavState(
            match_id=self.current_match_id,
            stage=self.current_stage,
            posse=self.current_posse,
            shooter_id=self.current_shooter_id,
            shooter_alias=self.current_shooter_alias,
        )

    def _load_nav_from_db(self):
        """Load navigation state from database (picks up changes from local web UI)"""
        nav = self.db.getNavState()
        self.current_match_id = nav['match_id']
        self.current_stage = nav['stage']
        self.current_posse = nav['posse']
        self.current_shooter_id = nav['shooter_id']
        self.current_shooter_alias = nav['shooter_alias']

    def precmd(self, line):
        """Reload navigation state from DB before each command"""
        self._load_nav_from_db()
        self._refresh_prompt()
        return line

    def _refresh_prompt(self):
        """Update the prompt string without syncing to DB"""
        parts = []
        if self.current_match_id:
            parts.append(f"M{self.current_match_id}")
        parts.append(f"S{self.current_stage}")
        parts.append(f"P{self.current_posse}")
        if self.current_shooter_alias:
            parts.append(f"Shooter:{self.current_shooter_alias}")
        if parts:
            self.prompt = f'(score {":".join(parts)}) '
        else:
            self.prompt = '(score) '

    def _update_prompt(self):
        self._refresh_prompt()
        self._sync_nav_to_db()
            
    def default(self, line):
        """
        Handle unknown syntax. 
        If a shooter is selected, try to interpret input as score data.
        """
        if self.current_shooter_id and line:
            # Check if the input looks like a score (Number, SDQ, DNF)
            parts = line.strip().split()
            if parts:
                first = parts[0].upper()
                is_score = False
                try:
                    float(first)
                    is_score = True
                except ValueError:
                    if first in ['SDQ', 'DNF', 'MDQ']:
                        is_score = True
                
                if is_score:
                    return self.do_score(line)

        print(f"Unknown command: {line.split()[0] if line.strip() else line}")
        print("Type 'help' for a list of commands.")

    def emptyline(self):
        """
        Handle empty line (Enter key).
        If in a match, show unscored shooters for current stage/posse.
        If all scored, offer to advance stage.
        """
        if not self.current_match_id:
            return 

        # Get current stage info
        stages = self.db.get_match_stages(self.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == self.current_stage), None)
        
        if not stage:
             return

        # Get roster
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        
        unscored = []
        for i, r in enumerate(roster, 1):
             score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], stage['stage_id'])
             if not score:
                 unscored.append((i, r['alias']))
        
        if unscored:
            print(f"\nUnscored shooters for Stage {self.current_stage}, Posse {self.current_posse}:")
            print(f"{'#':<4} {'Alias'}")
            print("-" * 30)
            for idx, alias in unscored:
                print(f"{idx:<4} {alias}")
        else:
            print(f"\nAll shooters in Posse {self.current_posse} have been scored for Stage {self.current_stage}.")
            
            # Check if there is a next stage
            next_stage_num = self.current_stage + 1
            next_stage = next((s for s in stages if s['stage_number'] == next_stage_num), None)
            
            if next_stage:
                confirm = input(f"Move to Stage {next_stage_num}? (Y/n) ")
                if confirm.lower() in ['', 'y', 'yes']:
                    self.current_stage = next_stage_num
                    self._update_prompt()
                    print(f"Switched to Stage {self.current_stage}")
            else:
                print("This was the final stage.")

    def _check_posse_stage_complete(self):
        """Check if all shooters in current posse have scores for current stage"""
        if not self.current_match_id:
            return True
            
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        stages = self.db.get_match_stages(self.current_match_id)
        stage_id = next((s['stage_id'] for s in stages if s['stage_number'] == self.current_stage), None)
        
        if not stage_id:
            return True
            
        unscored = []
        for r in roster:
            score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], stage_id)
            if not score:
                unscored.append(r['alias'])
                
        if unscored:
            print(f"Warning: The following shooters in Posse {self.current_posse} have not been scored for Stage {self.current_stage}:")
            for alias in unscored:
                print(f"  - {alias}")
            return False
            
        return True

    def _get_downloads_dir(self):
        """Return a writable Downloads directory, or None.
        Safe on all platforms - checks existence and write access first."""
        import os
        candidates = [
            '/storage/emulated/0/Download',
            '/sdcard/Download',
            os.path.join(os.environ.get('HOME', ''), 'storage', 'downloads'),
            os.path.join(os.environ.get('HOME', ''), 'Downloads'),
        ]
        for d in candidates:
            if os.path.isdir(d):
                try:
                    test_file = os.path.join(d, '.posse_test')
                    with open(test_file, 'w') as f:
                        f.write('test')
                    os.remove(test_file)
                    return d
                except (OSError, IOError):
                    continue
        return None

    def _resolve_match_arg(self, arg):
        """Resolve match ID from argument (ID or Name)"""
        if not arg:
            return self.current_match_id
        try:
            return int(arg)
        except ValueError:
            match = self.db.get_match_by_name(arg)
            if match:
                return match['match_id']
            return None

    def do_init(self, arg):
        """Initialize database: init"""
        self.db.init_database()
        print("Database initialized")
        
    def do_import(self, arg):
        """Import CSV: import <csv_file> [match_name]"""
        args = arg.split()
        if not args:
            print("Usage: import <csv_file> [match_name]")
            return
            
        filename = args[0]
        match_name = " ".join(args[1:]) if len(args) > 1 else None
        
        try:
            match_id = self.db.import_practiscore_csv(filename, match_name=match_name)
            self._switch_to_match(match_id)
            print(f"Imported match_id: {match_id}")
        except Exception as e:
            print(f"Error: {e}")
            
    def do_list(self, arg):
        """List all matches: list"""
        matches = self.db.list_matches()
        print(f"\n{'ID':<5} {'Name':<30} {'Date':<12} {'Stages':<8}")
        print("-" * 60)
        for m in matches:
            print(f"{m['match_id']:<5} {m['match_name']:<30} "
                  f"{m['match_date']:<12} {m['num_stages']:<8}")
                  
    def do_select_match(self, arg):
        """Select a match by ID or Name: select_match <match_id_or_name>"""
        if not arg:
            print("Usage: select_match <match_id_or_name>")
            return
            
        match_id = self._resolve_match_arg(arg)
        if match_id:
            match = self.db.get_match(match_id)
            if match:
                self._switch_to_match(match_id)
                print(f"Selected match: {match['match_name']}")
            else:
                print(f"Match ID {match_id} not found")
        else:
            print(f"Match '{arg}' not found")

    def _switch_to_match(self, match_id):
        """Switch context to a different match, resetting stage/posse/shooter
        to sensible defaults for the new match (first stage, posse 1, no shooter)."""
        self.current_match_id = match_id
        # Reset stage to the first available stage in the new match (or 1)
        try:
            stages = self.db.get_match_stages(match_id)
            self.current_stage = stages[0]['stage_number'] if stages else 1
        except Exception:
            self.current_stage = 1
        self.current_posse = 1
        self.current_shooter_id = None
        self.current_shooter_alias = None
        self._update_prompt()
    
    def do_clone_match(self, arg):
        """
        Clone an existing match to a new match: clone_match <source_match> <new_name>
        Copies stages and shooter roster (without scores).
        """
        args = arg.split(None, 1)  # Split into at most 2 parts
        if len(args) < 2:
            print("Usage: clone_match <source_match_id_or_name> <new_name>")
            return
        
        source_arg, new_name = args
        source_id = self._resolve_match_arg(source_arg)
        
        if not source_id:
            print(f"Source match '{source_arg}' not found")
            return
        
        try:
            new_match_id = self.db.clone_match(source_id, new_name.strip())
            self._switch_to_match(new_match_id)
            print(f"Cloned match to '{new_name}' (ID: {new_match_id})")
        except Exception as e:
            print(f"Error cloning match: {e}")

    def do_summary(self, arg):
        """Show match summary (simple table): summary [match_id_or_name]"""
        match_id = self._resolve_match_arg(arg)
            
        if not match_id:
            print("No match selected or found. Use 'summary <match_id_or_name>' or select a match first.")
            return
            
        try:
            results = self.db.get_match_results(match_id)
            match = self.db.get_match(match_id)
            print(f"\nResults for: {match['match_name']}")
            print(f"{'Rank':<5} {'Shooter':<25} {'Posse':<6} {'Total':<10} {'M':<5} {'P':<5}")
            print("-" * 62)
            for i, r in enumerate(results, 1):
                print(f"{i:<5} {r['alias']:<25} {r['posse_number']:<6} {r['match_total_time']:<10.2f} "
                      f"{r['match_total_misses']:<5} {r['match_total_penalties']:<5}")
        except Exception as e:
            print(f"Error retrieving results: {e}")

    def do_reorder(self, arg):
        """
        Reorder the current posse roster based on the entry order of scores for a stage.
        Usage: reorder [stage_number] (defaults to Stage 1)
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        stage_num = 1
        if arg:
            try:
                stage_num = int(arg)
            except ValueError:
                print("Invalid stage number")
                return
                
        try:
            count = self.db.reorder_posse_by_stage_entry(self.current_match_id, self.current_posse, stage_num)
            print(f"Reordered Posse {self.current_posse} based on score entry order for Stage {stage_num}.")
            print(f"(Found {count} scored shooters)")
            
            # Show new roster
            self.do_roster("")
            
        except Exception as e:
            print(f"Error reordering posse: {e}")

    def do_move_shooter(self, arg):
        """
        Move a shooter to a new position in the roster.
        Usage: move_shooter <from_index> <to_index>
        Example: move_shooter 4 1 (Moves shooter #4 to position #1)
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.split()
        if len(args) != 2:
            print("Usage: move_shooter <from_index> <to_index>")
            return
            
        try:
            from_idx = int(args[0])
            to_idx = int(args[1])
            
            roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
            if not (1 <= from_idx <= len(roster)) or not (1 <= to_idx <= len(roster)):
                 print(f"Indices must be between 1 and {len(roster)}")
                 return
                 
            # Roster is a list of dicts. Get the shooter IDs.
            shooter_ids = [r['shooter_id'] for r in roster]
            
            # Perform move in list
            # Adjust 1-based to 0-based
            item = shooter_ids.pop(from_idx - 1)
            shooter_ids.insert(to_idx - 1, item)
            
            # Update DB
            self.db.update_posse_order(self.current_match_id, self.current_posse, shooter_ids)
            print(f"Moved shooter from #{from_idx} to #{to_idx}")
            self.do_roster("")
            
        except ValueError:
            print("Invalid indices. Use numbers.")
        except Exception as e:
            print(f"Error moving shooter: {e}")

    def do_shooter_swap(self, arg):
        """
        Swap two shooters' positions in the roster.
        Usage: shooter_swap <index1> <index2>
        Example: shooter_swap 3 1 (Swaps shooter #3 and shooter #1)
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.split()
        if len(args) != 2:
            print("Usage: shooter_swap <index1> <index2>")
            return
            
        try:
            idx1 = int(args[0])
            idx2 = int(args[1])
            
            roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
            if not (1 <= idx1 <= len(roster)) or not (1 <= idx2 <= len(roster)):
                print(f"Indices must be between 1 and {len(roster)}")
                return
            
            if idx1 == idx2:
                print("Indices are the same, nothing to swap")
                return
                
            shooter_ids = [r['shooter_id'] for r in roster]
            shooter_ids[idx1 - 1], shooter_ids[idx2 - 1] = shooter_ids[idx2 - 1], shooter_ids[idx1 - 1]
            
            self.db.update_posse_order(self.current_match_id, self.current_posse, shooter_ids)
            print(f"Swapped #{idx1} ({roster[idx1-1]['alias']}) and #{idx2} ({roster[idx2-1]['alias']})")
            self.do_roster("")
            
        except ValueError:
            print("Invalid indices. Use numbers.")
        except Exception as e:
            print(f"Error swapping shooters: {e}")

    def do_shooter_insert(self, arg):
        """
        Move a roster shooter to a different position.
        Usage: shooter_insert <roster#> <new_position>
        Example: shooter_insert 5 2 (Moves shooter #5 to position 2)
        Uses roster numbers shown by the 'roster' command.
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.split()
        if len(args) != 2:
            print("Usage: shooter_insert <roster#> <new_position>")
            return
            
        try:
            src_num = int(args[0])
            position = int(args[1])
        except ValueError:
            print("Both arguments must be numbers")
            return
            
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        if not roster:
            print("Roster is empty")
            return
        
        if src_num < 1 or src_num > len(roster):
            print(f"Roster# must be between 1 and {len(roster)}")
            return
        
        if position < 1 or position > len(roster):
            print(f"Position must be between 1 and {len(roster)}")
            return
        
        if src_num == position:
            print("Already at that position")
            return
        
        shooter_id = roster[src_num - 1]['shooter_id']
        alias = roster[src_num - 1]['alias']
        
        shooter_ids = [r['shooter_id'] for r in roster]
        shooter_ids.pop(src_num - 1)
        shooter_ids.insert(position - 1, shooter_id)
        
        self.db.update_posse_order(self.current_match_id, self.current_posse, shooter_ids)
        print(f"Moved {alias} from position {src_num} to {position}")
        self.do_roster("")

    def do_set_order(self, arg):
        """
        Set the full shooting order by providing the list of current roster numbers.
        Usage: set_order <n1> <n2> <n3> ...
        Example: set_order 3 1 2 4
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.split()
        if not args:
            print("Usage: set_order <n1> <n2> ...")
            return
            
        try:
            indices = [int(x) for x in args]
            roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
            
            # Validate
            if len(indices) != len(roster):
                print(f"Error: You must provide exactly {len(roster)} numbers.")
                return
                
            current_set = set(range(1, len(roster) + 1))
            input_set = set(indices)
            
            if current_set != input_set:
                missing = current_set - input_set
                extra = input_set - current_set
                print("Error: Invalid sequence.")
                if missing: print(f"Missing: {missing}")
                if extra: print(f"Extra/Invalid: {extra}")
                return
                
            # Map indices to shooter IDs
            new_order_ids = []
            for idx in indices:
                new_order_ids.append(roster[idx-1]['shooter_id'])
                
            self.db.update_posse_order(self.current_match_id, self.current_posse, new_order_ids)
            print("Roster order updated.")
            self.do_roster("")
            
        except ValueError:
             print("Invalid input. Use numbers.")
        except Exception as e:
             print(f"Error setting order: {e}")

    def do_change_posse(self, arg):
        """
        Change a shooter's posse assignment: change_posse <alias> <new_posse>
        Example: change_posse "John Wayne" 2
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.rsplit(None, 1)
        if len(args) < 2:
            print("Usage: change_posse <alias> <new_posse>")
            return
            
        alias = args[0].strip()
        try:
            new_posse = int(args[1])
        except ValueError:
            print("Invalid posse number")
            return
            
        shooter = self.db.get_shooter_by_alias(alias)
        if not shooter:
            print(f"Shooter '{alias}' not found")
            return
            
        try:
            self.db.change_shooter_posse(self.current_match_id, shooter['shooter_id'], new_posse)
            print(f"Moved {alias} to Posse {new_posse}")
        except Exception as e:
            print(f"Error changing posse: {e}")

    def _is_web_mode(self):
        """Check if running inside WebShellBridge."""
        return hasattr(sys.stdout, 'input_queue')

    def _results_web(self, match_id, show_category):
        """Format results for web CLI - matches thermal printer format."""
        match = self.db.get_match(match_id)
        results = self.db.get_match_results(match_id)
        stages = self.db.get_match_stages(match_id)
        W = 32
        print("=" * W)
        name = match['match_name'][:W]
        print(name.center(W))
        print(match.get('match_date', '').center(W))
        print("=" * W)
        print("")
        print("OVERALL STANDINGS")
        print("-" * W)
        print(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
        print("-" * W)
        for rank, r in enumerate(results, 1):
            alias = r['alias'][:16]
            total = f"{r['match_total_time']:.2f}"
            print(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
        print("-" * W)
        print("")
        print("STAGE RESULTS")
        for stage in stages:
            print("")
            stage_name = f"Stage {stage['stage_number']}"
            print(stage_name.center(W))
            print(f"{'Rk':<3}{'Shooter':<15}{'Raw':>7}{'Tot':>7}")
            print("-" * W)
            stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
            for rank, sr in enumerate(stage_results, 1):
                score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
                if score:
                    alias = sr['alias'][:14]
                    if score.get('is_sdq'):
                        raw_str = "SDQ"
                    elif score.get('is_dnf'):
                        raw_str = "DNF"
                    else:
                        raw_str = f"{score['raw_time']:.2f}"
                    total_str = f"{score['stage_total']:.2f}"
                    print(f"{rank:<3}{alias:<15}{raw_str:>7}{total_str:>7}")
        clean_shooters = []
        for r in results:
            if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                    self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
                    clean_shooters.append(r['alias'])
        if clean_shooters:
            print("")
            print("CLEAN SHOOTERS")
            print("(No Misses/Penalties)")
            print("-" * W)
            for alias in clean_shooters:
                print(f"  {alias[:28]}")
            print(f"Total: {len(clean_shooters)}")
        if show_category:
            print("")
            print("CATEGORY STANDINGS")
            print("=" * W)
            categories = {}
            for r in results:
                cat = r.get('category') or 'Unassigned'
                if cat not in categories:
                    categories[cat] = []
                categories[cat].append(r)
            for cat_name in sorted(categories.keys()):
                cat_results = categories[cat_name]
                print("")
                print(cat_name.upper().center(W))
                print("-" * W)
                print(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
                print("-" * W)
                for rank, r in enumerate(cat_results, 1):
                    alias = r['alias'][:16]
                    total = f"{r['match_total_time']:.2f}"
                    print(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
                print("")
        print("")
        print("=" * W)
        print("")

    def do_results(self, arg):
        """
        Show detailed match results (formatted table): results [match_id_or_name] [audit|follow|category]
        Options:
          audit    - Show detailed log of score changes
          follow   - Live updates as scores are added (Ctrl-C to stop)
          category - Show results grouped by shooting category
        """
        import time
        
        # Parse args to handle optional flags
        args = arg.split()
        show_audit = False
        follow_mode = False
        show_category = False
        
        if 'audit' in args:
            show_audit = True
            args.remove('audit')
        if 'follow' in args:
            follow_mode = True
            args.remove('follow')
        if 'category' in args:
            show_category = True
            args.remove('category')
        
        match_arg = " ".join(args) if args else None
        match_id = self._resolve_match_arg(match_arg)
            
        if not match_id:
            print("No match selected or found. Use 'results <match_id_or_name>' or select a match first.")
            return

        if self._is_web_mode():
            try:
                self._results_web(match_id, show_category)
            except Exception as e:
                print(f"Error retrieving results: {e}")
            return
            
        try:
            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            
            # Calculate ranks for each stage
            stage_ranks = {}
            for stage in stages:
                s_id = stage['stage_id']
                s_results = self.db.get_stage_results(match_id, stage['stage_number'])
                stage_ranks[s_id] = {}
                for rank, r in enumerate(s_results, 1):
                     stage_ranks[s_id][r['shooter_id']] = rank

            # Calculate Shooter Index within Posse (for "shooter <n>" command)
            all_roster = self.db.get_posse_roster(match_id, posse_number=None)
            shooter_indices = {} # shooter_id -> index_in_posse
            
            current_posse = None
            current_idx = 0
            for r in all_roster:
                if r['posse_number'] != current_posse:
                    current_posse = r['posse_number']
                    current_idx = 0
                current_idx += 1
                shooter_indices[r['shooter_id']] = current_idx

            # Calculate Column Widths
            w_rank = 2 # Header "Rk"
            w_num = 1 # Header "#"
            w_name = 4
            w_total = 5
            w_penpts = 3 # Header "Pen"
            
            for i, r in enumerate(results, 1):
                w_rank = max(w_rank, len(str(i)))
                w_name = max(w_name, len(r['alias'][:20]))
                w_total = max(w_total, len(f"{r['match_total_time']:.2f}"))
                
                # Calculate penalty points
                pts = scoring_rules.penaltyPoints(r['match_total_misses'], r['match_total_penalties'])
                w_penpts = max(w_penpts, len(str(pts)))
                
                # Check index width
                idx = shooter_indices.get(r['shooter_id'], '?')
                w_num = max(w_num, len(str(idx)))
            
            # Tight packing: No extra padding in widths
            
            w_stg = 2
            w_raw = 3
            w_m = 1
            w_p = 1
            w_b = 1
            w_fin = 3
            w_rk = 2
            
            # Scan all scores
            for r in results:
                for stage in stages:
                    score = self.db.get_shooter_stage_score(match_id, r['shooter_id'], stage['stage_id'])
                    w_stg = max(w_stg, len(str(stage['stage_number'])))
                    if score:
                        raw_str = f"{score['raw_time']:.2f}"
                        if score.get('is_sdq'): raw_str = "SDQ"
                        elif score.get('is_dnf'): raw_str = "DNF"
                        
                        # Check edit status for formatting
                        if score.get('edit_count', 0) > 0:
                            raw_str += "*"
                        
                        w_raw = max(w_raw, len(raw_str))
                        if score['misses'] > 0: w_m = max(w_m, len(str(score['misses'])))
                        if score['penalties'] > 0: w_p = max(w_p, len(str(score['penalties'])))
                        if score['bonus'] > 0: w_b = max(w_b, len(str(score['bonus'])))
                        w_fin = max(w_fin, len(f"{score['stage_total']:.2f}"))
                        
                        if stage['stage_id'] in stage_ranks and r['shooter_id'] in stage_ranks[stage['stage_id']]:
                            w_rk = max(w_rk, len(str(stage_ranks[stage['stage_id']][r['shooter_id']])))

            # Tight packing: No extra padding in widths
            
            shooter_block_len = w_num + 1 + w_rank + 1 + w_name + 1 + w_total + 1 + w_penpts + 3
            stage_block_len = w_stg + 1 + w_raw + 1 + w_m + 1 + w_p + 1 + w_b + 1 + w_fin + 1 + w_rk + 3
            
            term_width = shutil.get_terminal_size((120, 24)).columns
            avail_width = term_width - shooter_block_len
            stages_per_row = max(1, avail_width // stage_block_len)
            
            print(f"\nResults for: {match['match_name']}")
            
            header = f"{'#':<{w_num}} {'Rk':<{w_rank}} {'Name':<{w_name}} {'Total':<{w_total}} {'Pen':<{w_penpts}} | "
            stage_header = f"{'S#':>{w_stg}} {'Raw':>{w_raw}} {'M':>{w_m}} {'P':>{w_p}} {'B':>{w_b}} {'Fin':>{w_fin}} {'Rk':>{w_rk}} | "
            sep_width = min(term_width, (shooter_block_len + stage_block_len * min(len(stages), stages_per_row)))
            
            def _render_rows(rows):
                """Render the stage-by-stage rows for a given list of results."""
                for i, r in enumerate(rows, 1):
                    s_rank = str(i)
                    s_num = str(shooter_indices.get(r['shooter_id'], '?'))
                    s_name = r['alias'][:20]

                    # Check for MDQ - show "MDQ" instead of 9999
                    mdq_status = self.db.is_shooter_mdq(match_id, r['shooter_id'])
                    if mdq_status:
                        s_total = "MDQ"
                        s_pts = "0"
                        # Apply red color to MDQ total
                        s_total_display = f"\033[91m{s_total:<{w_total}}\033[0m"
                    else:
                        s_total = f"{r['match_total_time']:.2f}"
                        pts = scoring_rules.penaltyPoints(r['match_total_misses'], r['match_total_penalties'])
                        s_pts = str(pts)
                        s_total_display = f"{s_total:<{w_total}}"

                    shooter_str = f"{s_num:<{w_num}} {s_rank:<{w_rank}} {s_name:<{w_name}} {s_total_display} {s_pts:<{w_penpts}} | "

                    stage_strings = []
                    for stage in stages:
                        score = self.db.get_shooter_stage_score(match_id, r['shooter_id'], stage['stage_id'])

                        s_num = str(stage['stage_number'])
                        s_raw = ""
                        s_m = ""
                        s_p = ""
                        s_b = ""
                        s_fin = ""
                        s_rk = ""

                        # Check for MDQ status
                        is_mdq_stage = mdq_status and mdq_status['mdq_stage'] == stage['stage_number']
                        is_after_mdq = mdq_status and stage['stage_number'] > mdq_status['mdq_stage']

                        if score:
                             if is_mdq_stage: s_raw = "MDQ"
                             elif score.get('is_sdq'): s_raw = "SDQ"
                             elif score.get('is_dnf'): s_raw = "DNF"
                             else: s_raw = f"{score['raw_time']:.2f}"

                             # Add asterisk if modified
                             if score.get('edit_count', 0) > 0:
                                 s_raw += "*"

                             if score['misses'] > 0: s_m = str(score['misses'])
                             if score['penalties'] > 0: s_p = str(score['penalties'])
                             if score['bonus'] > 0: s_b = str(score['bonus'])

                             s_fin = f"{score['stage_total']:.2f}"

                             if stage['stage_id'] in stage_ranks and r['shooter_id'] in stage_ranks[stage['stage_id']]:
                                 s_rk = str(stage_ranks[stage['stage_id']][r['shooter_id']])
                        elif is_after_mdq:
                             s_raw = "---"
                             s_fin = "---"

                        # Determine if this cell needs red highlighting
                        needs_red = (s_raw in ['SDQ', 'MDQ'] or
                                     is_mdq_stage or
                                     "*" in s_raw)

                        block_fmt = f"{s_num:>{w_stg}} {s_raw:>{w_raw}} {s_m:>{w_m}} {s_p:>{w_p}} {s_b:>{w_b}} {s_fin:>{w_fin}} {s_rk:>{w_rk}} | "

                        # Apply red color for SDQ/MDQ or modified scores
                        if needs_red:
                             colored_raw = f"\033[91m{s_raw:>{w_raw}}\033[0m"
                             block_fmt = f"{s_num:>{w_stg}} {colored_raw} {s_m:>{w_m}} {s_p:>{w_p}} {s_b:>{w_b}} {s_fin:>{w_fin}} {s_rk:>{w_rk}} | "

                        stage_strings.append(block_fmt)

                    for chunk_idx in range(0, len(stage_strings), stages_per_row):
                        chunk = stage_strings[chunk_idx:chunk_idx + stages_per_row]
                        prefix = shooter_str if chunk_idx == 0 else " " * shooter_block_len
                        print(prefix + "".join(chunk))

            if show_category:
                # Group results by category and render a stage-by-stage table per category
                cat_groups = {}
                for r in results:
                    cat = r.get('category') or 'Unassigned'
                    cat_groups.setdefault(cat, []).append(r)

                for cat_name in sorted(cat_groups.keys()):
                    cat_rows = cat_groups[cat_name]
                    print(f"\n\033[96mCategory: {cat_name}\033[0m  ({len(cat_rows)} shooter(s))")
                    print(header + (stage_header * min(len(stages), stages_per_row)))
                    print("-" * sep_width)
                    _render_rows(cat_rows)
            else:
                print(header + (stage_header * min(len(stages), stages_per_row)))
                print("-" * sep_width)
                _render_rows(results)
            
            # Show Audit Log if requested
            if show_audit:
                # Show DQ information (MDQ and SDQ)
                dq_info = self.db.get_match_dq_info(match_id)
                
                if dq_info['mdq'] or dq_info['sdq'] or dq_info['dnf']:
                    print("\n" + "="*60)
                    print("\033[91mDISQUALIFICATIONS & DNF\033[0m")
                    print("="*60)
                    
                    if dq_info['mdq']:
                        print("\n\033[91mMATCH DISQUALIFICATIONS (MDQ):\033[0m")
                        for mdq in dq_info['mdq']:
                            print(f"  {mdq['alias']} - Stage {mdq['stage']}")
                            print(f"    Reason: {mdq['reason'] or 'Not specified'}")
                            print(f"    By: {mdq['by'] or 'Unknown'}")
                    
                    if dq_info['sdq']:
                        print("\n\033[91mSTAGE DISQUALIFICATIONS (SDQ):\033[0m")
                        for sdq in dq_info['sdq']:
                            print(f"  {sdq['alias']} - Stage {sdq['stage']}")
                            if sdq['reason']:
                                print(f"    Reason: {sdq['reason']}")
                    
                    if dq_info['dnf']:
                        print("\n\033[93mDID NOT FINISH (DNF):\033[0m")
                        for dnf in dq_info['dnf']:
                            print(f"  {dnf['alias']} - Stage {dnf['stage']}")
                            if dnf['reason']:
                                print(f"    Reason: {dnf['reason']}")
                
                # Show score change audit log
                logs = self.db.get_match_audit_logs(match_id)
                if logs:
                    print("\n" + "="*60)
                    print("SCORE CHANGES")
                    print("="*60)
                    
                    for log in logs:
                        try:
                            prev = json.loads(log['previous_values'])
                            new = json.loads(log['new_values'])
                        except json.JSONDecodeError:
                            continue
                            
                        changes = []
                        key_map = {
                            'raw_time': 'Raw',
                            'misses': 'Misses', 
                            'penalties': 'Penalties', 
                            'bonus': 'Bonus', 
                            'is_sdq': 'SDQ', 
                            'is_dnf': 'DNF'
                        }
                        
                        for k, label in key_map.items():
                            v_old = prev.get(k)
                            v_new = new.get(k)
                            if str(v_old) != str(v_new):
                                changes.append(f"{label}: {v_old} -> {v_new}")
                                
                        if changes:
                            print(f"[{log['changed_at']}] Stage {log['stage_number']} - {log['alias']}")
                            print(f"  Changed by: {log['changed_by']}")
                            print(f"  Changes: {', '.join(changes)}")
                            print("-" * 40)
            
            # Clean Shooters Report (always show after results)
            clean_shooters = []
            for r in results:
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
                        clean_shooters.append(r['alias'])
            
            if clean_shooters:
                print("\n" + "="*60)
                print("\033[92mCLEAN SHOOTERS (No Misses or Penalties)\033[0m")
                print("="*60)
                for alias in clean_shooters:
                    print(f"  {alias}")
                print(f"\nTotal: {len(clean_shooters)} clean shooter(s)")
            
            # Category Results
            if show_category:
                print("\n" + "="*60)
                print("\033[96mCATEGORY STANDINGS\033[0m")
                print("="*60)
                
                # Group by category
                categories = {}
                for r in results:
                    cat = r.get('category') or 'Unassigned'
                    if cat not in categories:
                        categories[cat] = []
                    categories[cat].append(r)
                
                for cat_name in sorted(categories.keys()):
                    cat_results = categories[cat_name]
                    print(f"\n\033[93m{cat_name.upper()}\033[0m")
                    print("-" * 50)
                    print(f"{'Rk':<4}{'Shooter':<22}{'Time':>10}{'M':>4}{'P':>4}")
                    print("-" * 50)
                    
                    for rank, r in enumerate(cat_results, 1):
                        alias = r['alias'][:20]
                        total = f"{r['match_total_time']:.2f}"
                        print(f"{rank:<4}{alias:<22}{total:>10}{r['match_total_misses']:>4}{r['match_total_penalties']:>4}")
                    
                    print(f"  ({len(cat_results)} shooter(s) in category)")
                    
        except Exception as e:
            print(f"Error retrieving detailed results: {e}")
            return
        
        # Follow mode - watch for changes
        if follow_mode:
            print("\n" + "="*60)
            print("FOLLOW MODE - Watching for score updates (Ctrl-C to stop)")
            print("="*60)
            
            # Track what we've seen using timestamps
            last_score_time = self._get_last_score_time(match_id)
            last_audit_id = self._get_last_audit_id(match_id)
            
            try:
                while True:
                    time.sleep(2)  # Check every 2 seconds
                    
                    # Get only NEW scores since last check
                    new_scores = self._get_new_scores(match_id, last_score_time)
                    new_edits = self._get_new_edits(match_id, last_audit_id)
                    
                    for score in new_scores:
                        timestamp = score['scored_at'][:19] if score['scored_at'] else ''
                        alias = score['alias']
                        stage = score['stage_number']
                        posse = score['posse_number']
                        raw = score['raw_time']
                        misses = score['misses']
                        penalties = score['penalties']
                        bonus = score.get('bonus', 0)
                        total = score['stage_total']
                        
                        status = ""
                        if score.get('is_sdq'):
                            status = " \033[91m[SDQ]\033[0m"
                        elif score.get('is_dnf'):
                            status = " \033[93m[DNF]\033[0m"
                        
                        print(f"[{timestamp}] \033[92mP{posse}\033[0m S{stage} {alias}: "
                              f"{raw:.2f}s M:{misses} P:{penalties} B:{bonus} = {total:.2f}{status}")
                        
                        # Update last seen time
                        if score['scored_at'] and score['scored_at'] > (last_score_time or ''):
                            last_score_time = score['scored_at']
                    
                    for edit in new_edits:
                        timestamp = edit['changed_at'][:19] if edit['changed_at'] else ''
                        posse = edit.get('posse_number', '?')
                        print(f"[{timestamp}] \033[93m~EDIT\033[0m  \033[92mP{posse}\033[0m S{edit['stage_number']} {edit['alias']}: {edit['changes']}")
                        if edit.get('changed_by'):
                            print(f"         By: {edit['changed_by']}")
                        last_audit_id = edit['log_id']
                        
            except KeyboardInterrupt:
                print("\n\nFollow mode stopped.")
                  
    def _get_last_score_time(self, match_id):
        """Get the timestamp of the last score in the match"""
        cursor = self.db.conn.execute(
            """SELECT MAX(ss.scored_at) FROM stage_scores ss
               JOIN match_shooters ms ON ss.shooter_id = ms.shooter_id
               WHERE ms.match_id = ?""", (match_id,))
        result = cursor.fetchone()[0]
        return result if result else ''
    
    def _get_last_audit_id(self, match_id):
        """Get the last audit log ID for the match"""
        try:
            cursor = self.db.conn.execute(
                """SELECT MAX(log_id) FROM score_audit_log sal
                   JOIN match_shooters ms ON sal.shooter_id = ms.shooter_id
                   WHERE ms.match_id = ?""", (match_id,))
            result = cursor.fetchone()[0]
            return result if result else 0
        except Exception:
            return 0
    
    def _get_new_scores(self, match_id, since_time):
        """Get scores added after the given timestamp"""
        scores = []
        
        if since_time:
            cursor = self.db.conn.execute(
                """SELECT s.alias, st.stage_number, ss.raw_time, ss.misses, 
                          ss.penalties, ss.bonus, ss.stage_total, ss.is_sdq, ss.is_dnf,
                          ss.scored_at, ms.posse_number
                   FROM stage_scores ss
                   JOIN shooters s ON ss.shooter_id = s.shooter_id
                   JOIN stages st ON ss.stage_id = st.stage_id
                   JOIN match_shooters ms ON ss.shooter_id = ms.shooter_id AND st.match_id = ms.match_id
                   WHERE ms.match_id = ? AND ss.scored_at > ?
                   ORDER BY ss.scored_at ASC""", (match_id, since_time))
        else:
            return []  # No baseline, don't show anything
        
        for row in cursor.fetchall():
            scores.append({
                'alias': row['alias'],
                'stage_number': row['stage_number'],
                'posse_number': row['posse_number'],
                'raw_time': row['raw_time'],
                'misses': row['misses'],
                'penalties': row['penalties'],
                'bonus': row['bonus'],
                'stage_total': row['stage_total'],
                'is_sdq': row['is_sdq'],
                'is_dnf': row['is_dnf'],
                'scored_at': row['scored_at']
            })
        
        return scores
    
    def _get_new_edits(self, match_id, since_audit_id):
        """Get audit log entries since the given ID"""
        edits = []
        
        if not since_audit_id:
            return []
        
        try:
            cursor = self.db.conn.execute(
                """SELECT sal.log_id, sal.changed_by, sal.changed_at,
                          sal.previous_values, sal.new_values,
                          s.alias, st.stage_number, ms.posse_number
                   FROM score_audit_log sal
                   JOIN stage_scores ss ON sal.score_id = ss.score_id
                   JOIN shooters s ON ss.shooter_id = s.shooter_id
                   JOIN stages st ON ss.stage_id = st.stage_id
                   JOIN match_shooters ms ON ss.shooter_id = ms.shooter_id AND ss.match_id = ms.match_id
                   WHERE ms.match_id = ? AND sal.log_id > ?
                   ORDER BY sal.log_id ASC""", (match_id, since_audit_id))
            
            for row in cursor.fetchall():
                try:
                    prev = json.loads(row['previous_values']) if row['previous_values'] else {}
                    new = json.loads(row['new_values']) if row['new_values'] else {}
                    
                    changes = []
                    if prev.get('raw_time') != new.get('raw_time'):
                        changes.append(f"Raw: {prev.get('raw_time')}->{new.get('raw_time')}")
                    if prev.get('misses') != new.get('misses'):
                        changes.append(f"M: {prev.get('misses')}->{new.get('misses')}")
                    if prev.get('penalties') != new.get('penalties'):
                        changes.append(f"P: {prev.get('penalties')}->{new.get('penalties')}")
                    if prev.get('bonus') != new.get('bonus'):
                        changes.append(f"B: {prev.get('bonus')}->{new.get('bonus')}")
                    if prev.get('is_sdq') != new.get('is_sdq'):
                        changes.append(f"SDQ: {prev.get('is_sdq')}->{new.get('is_sdq')}")
                    if prev.get('is_dnf') != new.get('is_dnf'):
                        changes.append(f"DNF: {prev.get('is_dnf')}->{new.get('is_dnf')}")
                    if prev.get('stage_total') != new.get('stage_total'):
                        changes.append(f"Total: {prev.get('stage_total')}->{new.get('stage_total')}")
                    
                    edits.append({
                        'log_id': row['log_id'],
                        'alias': row['alias'],
                        'stage_number': row['stage_number'],
                        'posse_number': row['posse_number'],
                        'changes': ', '.join(changes),
                        'changed_by': row['changed_by'],
                        'changed_at': row['changed_at']
                    })
                except:
                    pass
        except Exception:
            pass  # Table may not exist
        
        return edits
                  
    def do_audit(self, arg):
        """
        Show score audit trail: audit [match_id_or_name] [--limit N] [--score ID]
        Lists score creates/updates with who, when, source, IP, and old -> new.
        """
        import shlex
        try:
            tokens = shlex.split(arg) if arg else []
        except ValueError:
            tokens = arg.split()
        limit = None
        score_id = None
        match_tokens = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ('--limit', '-n') and i + 1 < len(tokens):
                try:
                    limit = int(tokens[i + 1])
                except ValueError:
                    print("Invalid --limit value")
                    return
                i += 2
                continue
            if tok in ('--score', '-s') and i + 1 < len(tokens):
                try:
                    score_id = int(tokens[i + 1])
                except ValueError:
                    print("Invalid --score value")
                    return
                i += 2
                continue
            match_tokens.append(tok)
            i += 1

        match_arg = " ".join(match_tokens) if match_tokens else None
        match_id = self._resolve_match_arg(match_arg) if match_arg else self.current_match_id
        if not match_id:
            print("No match selected or found. Use 'audit <match_id_or_name>' or select a match first.")
            return

        logs = self.db.get_match_audit_logs(match_id, limit=limit, score_id=score_id)
        if not logs:
            print("No audit entries for this match.")
            return

        print(f"\nScore audit log for match {match_id} ({len(logs)} entries)")
        print("-" * 100)
        print(f"{'When':<19} {'Shooter':<14} {'Stg':>3} {'Action':<12} {'By':<14} "
              f"{'Src':<9} {'IP':<15} {'Changes'}")
        print("-" * 100)
        for row in logs:
            changes = []
            try:
                new = json.loads(row['new_values']) if row.get('new_values') else None
                prev = json.loads(row['previous_values']) if row.get('previous_values') else None
            except (ValueError, TypeError):
                new, prev = None, None

            if prev is None and new is not None:
                changes.append("new: raw=%s M%s P%s B%s total=%.2f" % (
                    new.get('raw_time'), new.get('misses'), new.get('penalties'),
                    new.get('bonus'), new.get('stage_total') or 0))
            elif prev is not None and new is not None:
                key_map = [('raw_time', 'Raw'), ('misses', 'M'), ('penalties', 'P'),
                           ('bonus', 'B'), ('is_sdq', 'SDQ'), ('is_dnf', 'DNF'),
                           ('stage_total', 'Total')]
                for key, label in key_map:
                    if str(prev.get(key)) != str(new.get(key)):
                        changes.append(f"{label}: {prev.get(key)}->{new.get(key)}")

            when = str(row.get('changed_at') or '')[:19]
            alias = str(row.get('alias') or '')[:13]
            stage = row.get('stage_number') if row.get('stage_number') is not None else ''
            action = row.get('action') or 'legacy'
            by = str(row.get('changed_by') or '')[:13]
            src = str(row.get('source') or '')[:8]
            ip = str(row.get('source_ip') or '')[:15]
            print(f"{when:<19} {alias:<14} {str(stage):>3} {action:<12} {by:<14} "
                  f"{src:<9} {ip:<15} {', '.join(changes)}")
        print("-" * 100)

    def do_p(self, arg):
        """Alias for posse command: p <number>"""
        return self.do_posse(arg)

    def do_posse(self, arg):
        """Set current posse: posse <number> (shortcut: p)"""
        if not arg:
            print(f"Current posse: {self.current_posse}")
            return
        try:
            self.current_posse = int(arg)
            self.current_shooter_id = None
            self.current_shooter_alias = None
            self._update_prompt()
            print(f"Posse set to {self.current_posse}")
            
            # Auto-select first unscored shooter in this posse
            if self.current_match_id:
                roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
                if roster:
                    stages = self.db.get_match_stages(self.current_match_id)
                    stage = next((s for s in stages if s['stage_number'] == self.current_stage), None)
                    
                    # Find first unscored shooter
                    first_unscored = None
                    if stage:
                        for r in roster:
                            score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], stage['stage_id'])
                            if not score:
                                first_unscored = r
                                break
                    
                    # If all are scored (or no stage), just pick first shooter
                    if first_unscored:
                        self.current_shooter_id = first_unscored['shooter_id']
                        self.current_shooter_alias = first_unscored['alias']
                    else:
                        self.current_shooter_id = roster[0]['shooter_id']
                        self.current_shooter_alias = roster[0]['alias']
                    
                    self._update_prompt()
                    idx = next((i+1 for i, r in enumerate(roster) if r['shooter_id'] == self.current_shooter_id), 1)
                    print(f"Auto-selected shooter: {self.current_shooter_alias} (#{idx})")
        except ValueError:
            print("Invalid posse number")

    def do_st(self, arg):
        """Alias for stage command: st <number>"""
        return self.do_stage(arg)

    def do_stage(self, arg):
        """Set current stage: stage <number> (shortcut: st)"""
        if not arg:
            print(f"Current stage: {self.current_stage}")
            return

        # Check completion of current stage before switching
        self._check_posse_stage_complete()

        try:
            previous_stage = self.current_stage
            self.current_stage = int(arg)
            self._update_prompt()
            print(f"Stage set to {self.current_stage}")
            if self.current_stage != previous_stage:
                try:
                    backup.backupOnStageChange(self.db)
                except Exception:
                    pass
        except ValueError:
            print("Invalid stage number")

    def do_ns(self, arg):
        """Alias for next_stage command: ns"""
        return self.do_next_stage(arg)

    def do_next_stage(self, arg):
        """
        Advance to the next stage: next_stage (shortcut: ns)
        Warns if there are unscored shooters in the current stage.
        Reports if all stages have been completed.
        """
        if not self.current_match_id:
            print("No match selected")
            return
        
        stages = self.db.get_match_stages(self.current_match_id)
        current_stage_obj = next((s for s in stages if s['stage_number'] == self.current_stage), None)
        
        if not current_stage_obj:
            print(f"Stage {self.current_stage} not found")
            return
        
        # Check for unscored shooters in current posse for current stage
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        unscored = []
        for r in roster:
            score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], current_stage_obj['stage_id'])
            if not score:
                unscored.append(r['alias'])
        
        if unscored:
            print(f"\n\033[93mWarning: {len(unscored)} unscored shooter(s) in Posse {self.current_posse} for Stage {self.current_stage}:\033[0m")
            for alias in unscored[:5]:
                print(f"  - {alias}")
            if len(unscored) > 5:
                print(f"  ... and {len(unscored) - 5} more")
            
            confirm = input("Continue to next stage anyway? (y/N) ")
            if confirm.lower() != 'y':
                print("Staying on current stage.")
                return
        
        # Find next stage
        next_stage_num = self.current_stage + 1
        next_stage_obj = next((s for s in stages if s['stage_number'] == next_stage_num), None)
        
        if not next_stage_obj:
            print(f"\n\033[92m*** Stage {self.current_stage} was the final stage! ***\033[0m")
            print("All stages complete for this posse.")
            return
        
        # Advance to next stage
        self.current_stage = next_stage_num
        self.current_shooter_id = None
        self.current_shooter_alias = None
        self._update_prompt()
        print(f"\nAdvanced to Stage {self.current_stage}")
        try:
            backup.backupOnStageChange(self.db)
        except Exception:
            pass
        
        # Auto-select first unscored shooter in new stage
        if roster:
            new_stage_obj = next((s for s in stages if s['stage_number'] == self.current_stage), None)
            if new_stage_obj:
                for r in roster:
                    score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], new_stage_obj['stage_id'])
                    if not score:
                        self.current_shooter_id = r['shooter_id']
                        self.current_shooter_alias = r['alias']
                        self._update_prompt()
                        idx = next((i+1 for i, rr in enumerate(roster) if rr['shooter_id'] == r['shooter_id']), 1)
                        print(f"Auto-selected shooter: {self.current_shooter_alias} (#{idx})")
                        break

    def do_participants(self, arg):
        """
        List all participants in the match: participants
        Shows Alias, Category, Posse, etc.
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        # Use get_posse_roster with None for posse_number to get all
        shooters = self.db.get_posse_roster(self.current_match_id, posse_number=None)
        
        if not shooters:
            print("No participants found in this match.")
            return
            
        print(f"\nParticipants for Match ID {self.current_match_id}")
        print(f"{'Posse':<6} {'Alias':<25} {'Category':<20} {'SASS #':<10}")
        print("-" * 64)
        
        for s in shooters:
            posse = str(s['posse_number'])
            alias = s['alias']
            cat = s['category'] or '-'
            sass_num = s['sass_number'] or '-'
            
            print(f"{posse:<6} {alias:<25} {cat:<20} {sass_num:<10}")
            
    def do_r(self, arg):
        """Alias for roster command: r"""
        return self.do_roster(arg)

    def do_roster(self, arg):
        """List roster for current posse with index numbers (shortcut: r)"""
        if not self.current_match_id:
            print("No match selected")
            return
            
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        print(f"\nRoster for Posse {self.current_posse} (Stage {self.current_stage})")
        print(f"{'#':<3} {'Alias':<25} {'Raw':<8} {'M':<4} {'P':<4} {'B':<4} {'Total':<8} {'Posse':<5}")
        print("-" * 67)
        
        # Get stage ID
        stages = self.db.get_match_stages(self.current_match_id)
        stage_id = next((s['stage_id'] for s in stages if s['stage_number'] == self.current_stage), None)
        
        for i, r in enumerate(roster, 1):
            shooter_id = r['shooter_id']
            alias = r['alias']
            posse = str(r['posse_number'])
            
            # Get score if exists
            raw, m, p, b, total = "-", "-", "-", "-", "-"
            if stage_id:
                score = self.db.get_shooter_stage_score(self.current_match_id, shooter_id, stage_id)
                if score:
                    raw = f"{score['raw_time']:.2f}"
                    m = str(score['misses'])
                    p = str(score['penalties'])
                    b = str(score['bonus'])
                    total = f"{score['stage_total']:.2f}"
            
            print(f"{i:<3} {alias:<25} {raw:<8} {m:<4} {p:<4} {b:<4} {total:<8} {posse:<5}")

    def do_create_match(self, arg):
        """
        Create a new match: create_match [name]
        Prompts for details if not provided.
        """
        match_name = arg
        if not match_name:
            match_name = input("Match Name: ")
            if not match_name:
                print("Match name required.")
                return
                
        match_date = input(f"Date [{datetime.now().strftime('%Y-%m-%d')}]: ")
        if not match_date:
            match_date = datetime.now().strftime('%Y-%m-%d')
            
        num_stages_str = input("Number of Stages [6]: ")
        num_stages = 6
        if num_stages_str:
            try:
                num_stages = int(num_stages_str)
            except ValueError:
                print("Invalid number, using 6")

        try:
            match_id = self.db.create_match(match_name, match_date, num_stages=num_stages)
            
            # Create stages
            for i in range(1, num_stages + 1):
                self.db.add_stage(match_id, i, f"Stage {i}")
                
            self._switch_to_match(match_id)
            print(f"Match created: {match_name} (ID: {match_id})")
        except Exception as e:
            print(f"Error creating match: {e}")

    def do_add_stage(self, arg):
        """
        Add a stage to current match: add_stage <number> [name]
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        args = arg.split()
        if not args:
            print("Usage: add_stage <number> [name]")
            return
            
        try:
            stage_num = int(args[0])
            stage_name = " ".join(args[1:]) if len(args) > 1 else f"Stage {stage_num}"
            
            # Check if stage already exists
            existing_stages = self.db.get_match_stages(self.current_match_id)
            if any(s['stage_number'] == stage_num for s in existing_stages):
                print(f"Stage {stage_num} already exists.")
                return
            
            self.db.add_stage(self.current_match_id, stage_num, stage_name)
            print(f"Added {stage_name}")
        except ValueError:
            print("Invalid stage number")
        except Exception as e:
            print(f"Error adding stage: {e}")

    def do_edit_stage(self, arg):
        """
        Edit an existing stage: edit_stage <number> [name=...] [shots=N]
        With no key=value args, prompts interactively for name and num_shots.
        Examples:
          edit_stage 3
          edit_stage 3 shots=20
          edit_stage 3 name="Bank Robbery" shots=24
        """
        if not self.current_match_id:
            print("No match selected")
            return

        args = arg.split()
        if not args:
            print("Usage: edit_stage <number> [name=...] [shots=N]")
            return

        try:
            stage_num = int(args[0])
        except ValueError:
            print("Invalid stage number")
            return

        stages = self.db.get_match_stages(self.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == stage_num), None)
        if not stage:
            print(f"Stage {stage_num} not found.")
            return

        new_name = None
        new_shots = None

        # Parse key=value args after the stage number
        rest = arg[len(args[0]):].strip()
        if rest:
            # Simple parser for name=... and shots=...
            import shlex
            try:
                tokens = shlex.split(rest)
            except ValueError:
                tokens = rest.split()
            for tok in tokens:
                if '=' not in tok:
                    print(f"Ignoring '{tok}' (expected key=value)")
                    continue
                k, v = tok.split('=', 1)
                k = k.strip().lower()
                v = v.strip()
                if k in ('name', 'stage_name'):
                    new_name = v
                elif k in ('shots', 'num_shots'):
                    try:
                        new_shots = int(v)
                    except ValueError:
                        print(f"Invalid shots value: {v}")
                        return
                else:
                    print(f"Unknown key: {k}")
                    return
        else:
            # Interactive prompts
            print(f"Editing Stage {stage_num}: {stage['stage_name']}")
            name_in = input(f"Stage Name [{stage['stage_name']}]: ").strip()
            if name_in:
                new_name = name_in
            shots_in = input(f"Number of Shots [{stage.get('num_shots', 24)}]: ").strip()
            if shots_in:
                try:
                    new_shots = int(shots_in)
                except ValueError:
                    print("Invalid number of shots")
                    return

        if new_name is None and new_shots is None:
            print("No changes made.")
            return

        try:
            ok = self.db.update_stage(self.current_match_id, stage_num,
                                      stage_name=new_name, num_shots=new_shots)
            if not ok:
                print(f"Stage {stage_num} not found.")
                return
            updates = []
            if new_name is not None:
                updates.append(f"name='{new_name}'")
            if new_shots is not None:
                updates.append(f"num_shots={new_shots}")
            print(f"Updated Stage {stage_num}: {', '.join(updates)}")
            if new_shots is not None and new_shots != stage.get('num_shots'):
                print("Note: SDQ/DNF stage_totals for this stage were recomputed.")
        except Exception as e:
            print(f"Error updating stage: {e}")

    def do_delete_stage(self, arg):
        """
        Delete a stage from current match: delete_stage <number>
        WARNING: This also deletes all scores for that stage.
        """
        if not self.current_match_id:
            print("No match selected")
            return

        if not arg:
            print("Usage: delete_stage <number>")
            return

        try:
            stage_num = int(arg.strip())
            stages = self.db.get_match_stages(self.current_match_id)
            stage = next((s for s in stages if s['stage_number'] == stage_num), None)
            if not stage:
                print(f"Stage {stage_num} not found.")
                return

            results = self.db.get_stage_results(self.current_match_id, stage_num)
            scored = [r for r in results if r.get('raw_time') is not None]
            if scored:
                print(f"WARNING: {len(scored)} shooter(s) already scored on {stage['stage_name']}!")
                print("Deleting this stage will permanently erase those scores.")
                confirm = input(f"Type YES to confirm: ")
                if confirm != 'YES':
                    print("Cancelled.")
                    return
            else:
                confirm = input(f"Delete {stage['stage_name']}? (y/N) ")
                if confirm.lower() != 'y':
                    print("Cancelled.")
                    return

            self.db.delete_stage(self.current_match_id, stage_num)
            print(f"Deleted {stage['stage_name']}.")
            if self.current_stage == stage_num:
                self.current_stage = 1
                self._update_prompt()
                print("Current stage reset to 1.")
        except ValueError:
            print("Invalid stage number")
        except Exception as e:
            print(f"Error deleting stage: {e}")

    def do_edit_shooter(self, arg):
        """
        Edit shooter details: edit_shooter <alias>
        Prompts for Alias, Category, and SASS Number.
        """
        if not arg:
            print("Usage: edit_shooter <alias>")
            return
            
        alias = arg.strip()
        
        shooter = self.db.get_shooter_by_alias(alias)
        if not shooter:
            print(f"Shooter '{alias}' not found")
            return
            
        print(f"Editing Shooter: {shooter['alias']}")
        
        new_alias = input(f"Alias [{shooter['alias']}]: ").strip()
        new_name = input(f"Real Name [{shooter.get('full_name') or ''}]: ").strip()
        new_cat = input(f"Category [{shooter['category'] or ''}]: ").strip()
        new_sass = input(f"SASS Number [{shooter['sass_number'] or ''}]: ").strip()
        new_email = input(f"Email [{shooter.get('email') or ''}]: ").strip()
        
        updates = {}
        old_alias = shooter['alias']
        if new_alias and new_alias.upper() != shooter['alias']:
             updates['alias'] = new_alias
        if new_name:
             updates['full_name'] = new_name
        if new_cat:
             updates['category'] = new_cat
        if new_sass:
             updates['sass_number'] = new_sass
        if new_email:
             updates['email'] = new_email
            
        if not updates:
            print("No changes made.")
            return
            
        try:
            self.db.update_shooter(
                shooter['shooter_id'], 
                alias=updates.get('alias'),
                full_name=updates.get('full_name'),
                category=updates.get('category'),
                sass_number=updates.get('sass_number'),
                email=updates.get('email')
            )
            
            # Handle shadow_shooters registry
            if 'alias' in updates:
                # Alias changed - update shadow record instead of creating duplicate
                self.db.update_shadow_shooter_alias(old_alias, updates['alias'])
            
            # Update shadow shooter with new details
            final_alias = updates.get('alias', shooter['alias']).upper()
            self.db.add_shadow_shooter(
                final_alias,
                updates.get('full_name', shooter.get('full_name')),
                updates.get('sass_number', shooter.get('sass_number')),
                updates.get('category', shooter.get('category')),
                updates.get('email', shooter.get('email'))
            )
            
            # If alias changed, update current selection if it was this shooter
            if 'alias' in updates and self.current_shooter_id == shooter['shooter_id']:
                 self.current_shooter_alias = updates['alias'].upper()
                 self._update_prompt()
                 
            print(f"Updated shooter details.")
        except Exception as e:
            print(f"Error updating shooter: {e}")

    def do_delete_shooter(self, arg):
        """
        Delete shooter from CURRENT MATCH: delete_shooter <alias>
        Removes the shooter and their scores from the current match only.
        The shooter record and shadow registry entry are kept.
        """
        if not arg:
            print("Usage: delete_shooter <alias>")
            return
        if not self.current_match_id:
            print("No match selected")
            return

        alias = arg.strip()
        shooter = self.db.get_shooter_by_alias(alias)

        if not shooter:
             print(f"Shooter '{alias}' not found.")
             return

        print(f"WARNING: You are about to delete '{shooter['alias']}' from the current match.")
        print("This will remove them and their scores from THIS match only.")
        confirm = input("Are you sure you want to proceed? (type 'yes' to confirm): ")

        if confirm == 'yes':
            try:
                removed = self.db.remove_shooter_from_match(self.current_match_id, shooter['shooter_id'])
                if removed:
                    if self.current_shooter_id == shooter['shooter_id']:
                        self.current_shooter_id = None
                        self.current_shooter_alias = None
                        self._update_prompt()
                    print(f"Shooter '{alias}' deleted from current match. (Shooter and shadow registry entry kept)")
                else:
                    print(f"Shooter '{alias}' is not in the current match")
            except Exception as e:
                print(f"Error deleting shooter: {e}")
        else:
            print("Deletion cancelled.")

    def do_remove_shooter(self, arg):
        """
        Remove shooter from match: remove_shooter <alias>
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            print("Usage: remove_shooter <alias>")
            return
            
        alias = arg
        shooter = self.db.get_shooter_by_alias(alias)
        if not shooter:
            print(f"Shooter '{alias}' not found")
            return
            
        # Confirm
        confirm = input(f"Remove {alias} and ALL scores from this match? (y/N) ")
        if confirm.lower() == 'y':
            try:
                removed = self.db.remove_shooter_from_match(self.current_match_id, shooter['shooter_id'])
                if removed:
                    print(f"Removed {alias} from match (shadow registry entry kept)")
                else:
                    print(f"{alias} is not in the current match")
                if self.current_shooter_id == shooter['shooter_id']:
                    self.current_shooter_id = None
                    self.current_shooter_alias = None
                    self._update_prompt()
            except Exception as e:
                print(f"Error removing shooter: {e}")

    def do_posse_leaders(self, arg):
        """
        Set posse leaders: posse_leaders <posse_num>
        Prompts for Leader and Assistant.
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            print("Usage: posse_leaders <posse_num>")
            return
            
        try:
            posse_num = int(arg)
            
            leader = input("Posse Leader: ")
            assistant = input("Assistant Leader: ")
            
            self.db.set_posse_leaders(self.current_match_id, posse_num, leader, assistant)
            print(f"Updated leaders for Posse {posse_num}")
            
        except ValueError:
            print("Invalid posse number")
        except Exception as e:
            print(f"Error setting leaders: {e}")

    def do_shadow_list(self, arg):
        """List all shooters in the shadow shooter registry.
        Each shooter is shown with an index number (#) that can be used with
        'shadow_add_shooters' to add multiple shooters at once."""
        shooters = self.db.get_all_shadow_shooters()
        if not shooters:
            print("Shadow shooter registry is empty.")
            self._shadow_index_cache = []
            return
        
        # Cache the displayed order so shadow_add_shooters can reference indices.
        # Always sorted by alias (matches DB ORDER BY alias), so numbers are stable
        # whether or not the user has run shadow_list first.
        self._shadow_index_cache = [s['alias'] for s in shooters]
        
        # Calculate column widths based on data
        w_idx = max(2, len(str(len(shooters))))
        w_alias = max(5, max(len(s['alias'] or '') for s in shooters))
        w_name = max(4, max(len(s['full_name'] or '') for s in shooters))
        w_cat = max(8, max(len(s['category'] or '') for s in shooters))
        w_sass = max(6, max(len(s['sass_number'] or '') for s in shooters))
        w_email = max(5, max(len(s['email'] or '') for s in shooters))
        w_last = 10
        
        # Cap widths for readability
        w_alias = min(w_alias, 20)
        w_name = min(w_name, 20)
        w_cat = min(w_cat, 12)
        w_sass = min(w_sass, 10)
        w_email = min(w_email, 30)
        
        total_width = w_idx + w_alias + w_name + w_cat + w_sass + w_email + w_last + 12
        
        print()
        print(f"{'#':<{w_idx}}  {'Alias':<{w_alias}}  {'Name':<{w_name}}  {'Category':<{w_cat}}  {'SASS #':<{w_sass}}  {'Email':<{w_email}}  {'Last Match':<{w_last}}")
        print("-" * total_width)
        for i, s in enumerate(shooters, start=1):
            alias = (s['alias'] or '')[:w_alias]
            name = (s['full_name'] or '')[:w_name]
            cat = (s['category'] or '')[:w_cat]
            sass = (s['sass_number'] or '')[:w_sass]
            email = (s['email'] or '')[:w_email]
            last = s['last_match_date'] or ''
            print(f"{i:<{w_idx}}  {alias:<{w_alias}}  {name:<{w_name}}  {cat:<{w_cat}}  {sass:<{w_sass}}  {email:<{w_email}}  {last:<{w_last}}")
        print(f"\nTotal: {len(shooters)} shooters")
        print("Tip: use 'shadow_add_shooters 1 3 5' to add by number,")
        print("     or 'shadow_add_shooters ALIAS1 ALIAS2' to add by alias.")
    
    def do_shadow_add(self, arg):
        """Add all shooters from current match to the shadow registry"""
        if not self.current_match_id:
            print("No match selected")
            return
        
        roster = self.db.get_posse_roster(self.current_match_id, posse_number=None)
        if not roster:
            print("No shooters in current match")
            return
        
        match = self.db.get_match(self.current_match_id)
        match_date = match['match_date'] if match else None
        
        count = 0
        for r in roster:
            shooter = self.db.get_shooter(r['shooter_id'])
            if shooter:
                self.db.add_shadow_shooter(
                    shooter['alias'],
                    shooter.get('full_name'),
                    shooter.get('sass_number'),
                    shooter.get('category'),
                    shooter.get('email'),
                    match_date
                )
                count += 1
        
        print(f"Added {count} shooters to shadow registry")
    
    def do_shadow_delete(self, arg):
        """
        Delete a shooter from the shadow registry: shadow_delete <alias>
        """
        if not arg:
            print("Usage: shadow_delete <alias>")
            return
        
        alias = arg.strip().upper()
        
        # Check if shooter exists
        shooter = self.db.get_shadow_shooter_by_alias(alias)
        if not shooter:
            print(f"Shooter '{alias}' not found in shadow registry")
            return
        
        confirm = input(f"Delete '{alias}' from shadow registry? (y/N) ")
        if confirm.lower() == 'y':
            self.db.delete_shadow_shooter(alias)
            print(f"Deleted '{alias}' from shadow registry.")
        else:
            print("Cancelled.")

    def do_shadow_clear(self, arg):
        """
        Clear shadow shooter registry.
        Keeps shooters from current match if one is selected.
        """
        if self.current_match_id:
            # Get shooters in current match
            roster = self.db.get_posse_roster(self.current_match_id, posse_number=None)
            keep_aliases = [r['alias'].upper() for r in roster]
            count = self.db.clear_shadow_shooters(keep_aliases)
            print(f"Cleared {count} shooters from shadow registry.")
            print(f"Kept {len(keep_aliases)} shooters from current match.")
        else:
            confirm = input("No match selected. Clear ALL shadow shooters? (y/N) ")
            if confirm.lower() == 'y':
                count = self.db.clear_shadow_shooters()
                print(f"Cleared {count} shooters from shadow registry.")
            else:
                print("Cancelled.")

    def do_shadow_load(self, arg):
        """
        Load shooters from CSV into shadow registry: shadow_load <csv_file>
        First row must contain column headers. Recognized columns:
        - alias (required), name/full_name, email, sass_number, category
        Unrecognized columns will be added to the schema.
        """
        if not arg:
            print("Usage: shadow_load <csv_file>")
            return
            
        import csv
        filename = arg.strip()
        
        # Column name mapping (CSV header -> database field)
        column_map = {
            'alias': 'alias',
            'name': 'full_name',
            'full_name': 'full_name',
            'fullname': 'full_name',
            'email': 'email',
            'e-mail': 'email',
            'email_address': 'email',
            'sass_number': 'sass_number',
            'sass': 'sass_number',
            'sassnumber': 'sass_number',
            'sass_no': 'sass_number',
            'category': 'category',
            'cat': 'category',
        }
        
        try:
            with open(filename, 'r', newline='', encoding='utf-8') as f:
                reader = csv.reader(f)
                headers = next(reader)
                
                # Normalize headers and map to db fields
                header_mapping = []  # (csv_index, db_field)
                existing_columns = self.db.get_shadow_shooter_columns()
                
                for i, h in enumerate(headers):
                    h_lower = h.strip().lower().replace(' ', '_')
                    
                    if h_lower in column_map:
                        db_field = column_map[h_lower]
                    elif h_lower in existing_columns:
                        db_field = h_lower
                    else:
                        # New column - add to schema
                        print(f"Adding new column to schema: {h_lower}")
                        db_field = self.db.add_shadow_shooter_column(h_lower)
                        existing_columns.append(db_field)
                    
                    header_mapping.append((i, db_field))
                
                # Check for alias column
                alias_idx = None
                for i, (csv_idx, db_field) in enumerate(header_mapping):
                    if db_field == 'alias':
                        alias_idx = csv_idx
                        break
                
                if alias_idx is None:
                    print("Error: CSV must have an 'alias' column")
                    return
                
                added = 0
                updated = 0
                skipped = 0
                
                for row_num, row in enumerate(reader, 2):
                    if not row or not row[alias_idx].strip():
                        continue
                    
                    alias = row[alias_idx].strip()
                    
                    # Build data dict from row
                    row_data = {}
                    for csv_idx, db_field in header_mapping:
                        if csv_idx < len(row) and db_field != 'alias':
                            value = row[csv_idx].strip() if row[csv_idx] else None
                            
                            # Validate email
                            if db_field == 'email' and value:
                                if '@' not in value:
                                    print(f"Row {row_num}: Invalid email '{value}' for {alias} - skipping email")
                                    value = None
                            
                            if value:
                                row_data[db_field] = value
                    
                    # Check if shooter exists
                    existing = self.db.get_shadow_shooter_by_alias(alias)
                    
                    if existing:
                        # Check for conflicts and fill empty slots
                        conflicts = []
                        updates = {}
                        
                        for field, new_value in row_data.items():
                            old_value = existing.get(field)
                            if old_value and new_value and old_value != new_value:
                                conflicts.append((field, old_value, new_value))
                            elif not old_value and new_value:
                                updates[field] = new_value
                        
                        # Handle conflicts
                        for field, old_val, new_val in conflicts:
                            print(f"\n{alias}: {field} conflict")
                            print(f"  Existing: {old_val}")
                            print(f"  Incoming: {new_val}")
                            confirm = input("Replace with incoming? (y/N) ")
                            if confirm.lower() == 'y':
                                updates[field] = new_val
                        
                        # Apply updates
                        if updates:
                            for field, value in updates.items():
                                self.db.update_shadow_shooter_field(alias, field, value)
                            updated += 1
                        else:
                            skipped += 1
                    else:
                        # New shooter - add to registry
                        self.db.add_shadow_shooter(
                            alias,
                            row_data.get('full_name'),
                            row_data.get('sass_number'),
                            row_data.get('category'),
                            row_data.get('email')
                        )
                        added += 1
                
                print(f"\nLoaded from {filename}:")
                print(f"  Added: {added}")
                print(f"  Updated: {updated}")
                print(f"  Skipped (no changes): {skipped}")
                
        except FileNotFoundError:
            print(f"Error: File '{filename}' not found")
        except Exception as e:
            print(f"Error loading CSV: {e}")

    def complete_add_shooter(self, text, line, begidx, endidx):
        """Autocomplete for add_shooter using shadow shooter registry"""
        if not text:
            shooters = self.db.get_all_shadow_shooters()
            return [s['alias'] for s in shooters[:20]]
        
        matches = self.db.search_shadow_shooters(text)
        return [s['alias'] for s in matches]
    
    def do_add_shooter(self, arg):
        """
        Add a shooter to the current posse: add_shooter <alias>
        If the shooter doesn't exist in the database, they will be created.
        Tab completion uses the shadow shooter registry.
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            print("Usage: add_shooter <alias>")
            return
            
        alias = arg.strip()
        
        # Check if shooter exists in DB
        shooter = self.db.get_shooter_by_alias(alias)
        shooter_id = None
        
        if shooter:
            shooter_id = shooter['shooter_id']
            print(f"Found existing shooter: {shooter['alias']}")
            # Check if shadow has data we're missing
            shadow = self.db.get_shadow_shooter_by_alias(alias)
            if shadow:
                updates_made = []
                if shadow.get('email') and not shooter.get('email'):
                    self.db.update_shooter(shooter_id, email=shadow['email'])
                    updates_made.append('email')
                if shadow.get('full_name') and not shooter.get('full_name'):
                    self.db.update_shooter(shooter_id, full_name=shadow['full_name'])
                    updates_made.append('name')
                if shadow.get('category') and not shooter.get('category'):
                    self.db.update_shooter(shooter_id, category=shadow['category'])
                    updates_made.append('category')
                if shadow.get('sass_number') and not shooter.get('sass_number'):
                    self.db.update_shooter(shooter_id, sass_number=shadow['sass_number'])
                    updates_made.append('sass#')
                if updates_made:
                    print(f"  Updated from shadow registry: {', '.join(updates_made)}")
        else:
            # Check shadow registry for shooter data
            shadow = self.db.get_shadow_shooter_by_alias(alias)
            if shadow:
                print(f"Creating new shooter from shadow registry: {alias}")
                try:
                    shooter_id = self.db.add_shooter(
                        alias,
                        full_name=shadow.get('full_name'),
                        sass_number=shadow.get('sass_number'),
                        category=shadow.get('category'),
                        email=shadow.get('email')
                    )
                except Exception as e:
                    print(f"Error creating shooter: {e}")
                    return
            else:
                print(f"Creating new shooter: {alias}")
                try:
                    shooter_id = self.db.add_shooter(alias)
                except Exception as e:
                    print(f"Error creating shooter: {e}")
                    return

        # Add to match/posse
        try:
            # Calculate next shooting order
            roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
            next_order = len(roster) + 1
            if roster:
                max_order = max(r['shooting_order'] for r in roster)
                next_order = max_order + 1
            
            self.db.add_shooter_to_match(
                self.current_match_id, 
                shooter_id, 
                self.current_posse, 
                next_order
            )
            print(f"Added {alias} to Posse {self.current_posse}")

            # Walk-on sync: tell the master about this shooter (no-op on master).
            try:
                from tablet_sync import maybe_enqueue_roster
                srow = self.db.get_shooter_by_alias(alias) or {}
                maybe_enqueue_roster(
                    self.db, self.current_match_id, srow.get('alias') or alias,
                    full_name=srow.get('full_name'),
                    sass_number=srow.get('sass_number'),
                    category=srow.get('category'),
                    email=srow.get('email'),
                    posse_number=self.current_posse,
                    shooting_order=next_order)
            except Exception:
                pass
            
            # Refresh roster cache if we had one? No, we query DB directly.
            
        except Exception as e:
            print(f"Error adding shooter to match: {e}")

    def complete_shadow_add_shooters(self, text, line, begidx, endidx):
        """Autocomplete for shadow_add_shooters using shadow shooter registry"""
        if not text:
            shooters = self.db.get_all_shadow_shooters()
            return [s['alias'] for s in shooters[:20]]
        matches = self.db.search_shadow_shooters(text)
        return [s['alias'] for s in matches]

    def do_shadow_add_shooters(self, arg):
        """
        Add multiple shooters from the shadow registry to the current posse.
        Usage: shadow_add_shooters <token> [<token> ...]
        Tokens may be:
          - shadow registry index numbers (as shown by 'shadow_list'), e.g. 1 3 5
          - aliases, e.g. SLIM TEX BUCK
          - inclusive ranges of indices, e.g. 1-5
        Example: shadow_add_shooters 1 3 7-10 SLIM
        """
        if not self.current_match_id:
            print("No match selected")
            return
        if not arg.strip():
            print("Usage: shadow_add_shooters <index_or_alias> [<index_or_alias> ...]")
            print("Run 'shadow_list' to see indices.")
            return

        # Make sure we have an index cache to resolve numeric tokens
        cache = getattr(self, '_shadow_index_cache', None)
        if not cache:
            shooters = self.db.get_all_shadow_shooters()
            cache = [s['alias'] for s in shooters]
            self._shadow_index_cache = cache

        tokens = arg.split()
        resolved = []  # list of (token, alias_or_None, error_or_None)
        seen = set()

        def add_resolved(token, alias):
            up = alias.upper()
            if up in seen:
                resolved.append((token, alias, 'duplicate'))
            else:
                seen.add(up)
                resolved.append((token, alias, None))

        for tok in tokens:
            # Range like 3-7
            if '-' in tok and all(p.isdigit() for p in tok.split('-', 1)):
                lo_s, hi_s = tok.split('-', 1)
                lo, hi = int(lo_s), int(hi_s)
                if lo > hi:
                    lo, hi = hi, lo
                for n in range(lo, hi + 1):
                    if 1 <= n <= len(cache):
                        add_resolved(f"{tok}({n})", cache[n - 1])
                    else:
                        resolved.append((f"{tok}({n})", None, 'out of range'))
            elif tok.isdigit():
                n = int(tok)
                if 1 <= n <= len(cache):
                    add_resolved(tok, cache[n - 1])
                else:
                    resolved.append((tok, None, 'out of range'))
            else:
                # Treat as alias
                add_resolved(tok, tok)

        added = 0
        skipped = 0
        for tok, alias, err in resolved:
            if err == 'duplicate':
                print(f"  [{tok}] skipped: duplicate of an earlier token")
                skipped += 1
                continue
            if err:
                print(f"  [{tok}] error: {err}")
                skipped += 1
                continue
            try:
                self.do_add_shooter(alias)
                added += 1
            except Exception as e:
                print(f"  [{tok} -> {alias}] error: {e}")
                skipped += 1

        print(f"\nshadow_add_shooters: {added} added, {skipped} skipped")

    def do_s(self, arg):
        """Alias for shooter command: s <alias> OR s <number>"""
        return self.do_shooter(arg)

    def complete_s(self, text, line, begidx, endidx):
        """Autocomplete for s command (alias for shooter)"""
        return self.complete_shooter(text, line, begidx, endidx)

    def do_shooter(self, arg):
        """
        Select a shooter for scoring: shooter <alias> OR shooter <number>
        Shortcut: s <alias> OR s <number>
        Use 'roster' to see shooter numbers.
        This makes subsequent 'score' commands apply to this shooter automatically.
        """
        if not arg:
            if self.current_shooter_alias:
                print(f"Current shooter: {self.current_shooter_alias}")
            else:
                print("No shooter selected")
            return

        # Handle numeric selection
        if arg.isdigit():
            num = int(arg)
            
            # 1. Try as Roster Index (if match selected)
            if self.current_match_id:
                roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
                if 1 <= num <= len(roster):
                    # Select shooter by index
                    shooter_data = roster[num-1]
                    self.current_shooter_id = shooter_data['shooter_id']
                    self.current_shooter_alias = shooter_data['alias']
                    self._update_prompt()
                    print(f"Selected shooter: {self.current_shooter_alias} (#{num})")
                    return
                else:
                     print(f"Invalid shooter number. Range: 1-{len(roster)}")
                     return

            print("No match selected.")
            return
            
        # Handle explicit Shooter ID selection (e.g. s12)
        if arg.lower().startswith('s') and arg[1:].isdigit():
            try:
                shooter_id = int(arg[1:])
                shooter = self.db.get_shooter(shooter_id)
                if shooter:
                    self.current_shooter_id = shooter['shooter_id']
                    self.current_shooter_alias = shooter['alias']
                    self._update_prompt()
                    print(f"Selected shooter: {self.current_shooter_alias} (ID: s{shooter_id})")
                    return
                else:
                    print(f"Shooter ID s{shooter_id} not found.")
                    return
            except ValueError:
                pass # Fall through to alias lookup if parsing failed

        # Handle alias selection (exact or partial)
        alias_query = arg.strip()
        
        # 1. Try exact match first (case-insensitive)
        shooter = self.db.get_shooter_by_alias(alias_query)
        
        if not shooter and self.current_match_id:
            # 2. Try partial match within current match roster
            roster = self.db.get_posse_roster(self.current_match_id, posse_number=None)
            matches = []
            for r in roster:
                if r['alias'].lower().startswith(alias_query.lower()):
                    matches.append(r)
            
            if len(matches) == 1:
                # Found unique partial match
                shooter = matches[0] # This is a dict from roster view/query
                # Note: roster dict has 'shooter_id' and 'alias' which is what we need
            elif len(matches) > 1:
                print(f"Ambiguous shooter alias '{alias_query}'. Matches:")
                for m in matches:
                    print(f"  - {m['alias']}")
                return
            # If 0 matches, we fall through to "not found" logic below
        
        # Check if shooter exists in DB (either from exact match or unique partial match)
        if not shooter:
            # Last ditch: check if it's an exact match in the full DB even if not in roster
            # (Already done by first check above)
            print(f"Shooter '{alias_query}' not found in database or current match.")
            print(f"To create and add them to this posse, run: add_shooter {alias_query}")
            return

        # Check if shooter is in current posse
        if self.current_match_id:
            roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
            in_posse = any(r['shooter_id'] == shooter['shooter_id'] for r in roster)
            
            if not in_posse:
                print(f"Warning: '{shooter['alias']}' is not in Posse {self.current_posse}.")
                print("Shooters in this posse:")
                for i, r in enumerate(roster, 1):
                    print(f"  {i}. {r['alias']}")
                print(f"\nTo add '{shooter['alias']}' to this posse, run: add_shooter {shooter['alias']}")
                return
            
        self.current_shooter_id = shooter['shooter_id']
        self.current_shooter_alias = shooter['alias']
        self._update_prompt()
        print(f"Selected shooter: {self.current_shooter_alias}")
        
    def do_n(self, arg):
        """Alias for next command: n [score]"""
        return self.do_next(arg)

    def do_next(self, arg):
        """
        Select the next unscored shooter in the current posse/stage order.
        Shortcut: n [score]
        If a score is provided (e.g., 'n 2532' or 'n c/r'), it will be applied to the next shooter.
        """
        if not self.current_match_id:
             print("No match selected")
             return

        stages = self.db.get_match_stages(self.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == self.current_stage), None)
        if not stage:
             print(f"Stage {self.current_stage} not found")
             return

        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        
        if not roster:
            print("No shooters in this posse. Use 'add_shooter <alias>' to add shooters.")
            return
        
        # Find first unscored shooter
        # Logic: 
        # 1. If a shooter is currently selected, start searching AFTER them.
        # 2. If no shooter selected (or reached end), wrap around or start from beginning.
        
        start_idx = 0
        if self.current_shooter_id:
            for i, r in enumerate(roster):
                if r['shooter_id'] == self.current_shooter_id:
                    start_idx = i + 1
                    break
        
        # Search forward from start_idx
        found = None
        
        # Two passes: start_idx -> end, then 0 -> start_idx (wrap around)
        search_sequence = list(range(start_idx, len(roster))) + list(range(0, start_idx))
        
        for i in search_sequence:
            r = roster[i]
            score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], stage['stage_id'])
            if not score:
                found = r
                break
                
        if found:
            self.current_shooter_id = found['shooter_id']
            self.current_shooter_alias = found['alias']
            self._update_prompt()
            # Calculate 1-based roster index for display
            idx = next((i+1 for i, r in enumerate(roster) if r['shooter_id'] == found['shooter_id']), '?')
            print(f"Selected next unscored shooter: {found['alias']} (#{idx})")
            
            # If a score was passed, apply it immediately
            if arg and arg.strip():
                self.do_score(arg)
        else:
            print("All shooters in this posse have been scored for this stage.")

    def complete_shooter(self, text, line, begidx, endidx):
        """Autocomplete for shooter command"""
        return self.complete_score(text, line, begidx, endidx)

    def do_score(self, arg):
        """
        Score a shooter: score <alias> <raw> [misses] [penalties] [bonus]
        OR if shooter selected: score <raw> [misses] [penalties] [bonus]
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            print(f"\nScoring Header for Posse {self.current_posse} Stage {self.current_stage}")
            print(f"{'Alias':<25} {'Raw':<8} {'M':<4} {'P':<4} {'B':<4}")
            return
            
        # Parse arguments
        parts = arg.split()
        
        # Determine if we have an explicit alias or are using selected shooter
        # Logic: If the first argument looks like a raw time (number, SDQ, DNF),
        # and we have a current shooter, use current shooter.
        
        first_arg = parts[0].upper()
        is_raw_time = False
        try:
            float(first_arg)
            is_raw_time = True
        except ValueError:
            if first_arg in ['SDQ', 'DNF', 'MDQ']:
                is_raw_time = True
                
        scores_start_idx = 0
        alias = None
        
        if is_raw_time and self.current_shooter_id:
            # Use selected shooter
            alias = self.current_shooter_alias
            scores_start_idx = 0
        else:
            # Try to parse alias from front
            # Re-use previous logic: pop numbers from end
            scores = []
            alias_parts = parts[:]
            
            # Pop numbers from the end
            while alias_parts:
                last = alias_parts[-1]
                try:
                    float(last)
                    scores.insert(0, alias_parts.pop())
                except ValueError:
                    if last.upper() in ['SDQ', 'DNF', 'MDQ']:
                         scores.insert(0, alias_parts.pop())
                    else:
                         break
            
            if not scores:
                print("Error: No raw time provided")
                return
            
            alias = " ".join(alias_parts)
            if not alias:
                # Edge case: if no alias found, maybe they meant to use selected shooter 
                # but format was weird? Or just forgot alias.
                if self.current_shooter_id:
                    # If we have scores but no alias parts, and a shooter is selected,
                    # it implies the first part was actually a score (which we popped).
                    # But wait, if 'is_raw_time' was false, then first arg wasn't a simple number.
                    # It could be that logic above failed.
                    pass
                print("Error: No alias provided or invalid score format")
                return
                
            # Re-construct scores list from what we popped
            parts = scores
            scores_start_idx = 0

        # Parse scores from parts[scores_start_idx:]
        score_args = parts[scores_start_idx:]
        
        if not score_args:
             print("Error: No raw time provided")
             return
             
        raw_str = score_args[0]
        misses = int(score_args[1]) if len(score_args) > 1 else 0
        penalties = int(score_args[2]) if len(score_args) > 2 else 0
        bonus = int(score_args[3]) if len(score_args) > 3 else 0
        
        # Cowboy action rules: typically 1 procedural per stage, but a
        # procedural plus a safety is allowed (both 10pt penalties). Warn
        # but allow.
        if penalties > 1:
            print(f"\033[93mNote: {penalties} penalties recorded (e.g. procedural + safety).\033[0m")
        
        is_sdq = False
        is_dnf = False
        is_mdq = False
        raw_time = 0.0
        
        if raw_str.upper() == 'SDQ':
            is_sdq = True
            raw_time = 0.0
        elif raw_str.upper() == 'MDQ':
            is_mdq = True
            is_sdq = True  # MDQ counts as SDQ for the current stage
            raw_time = 0.0
        elif raw_str.upper() == 'DNF':
            is_dnf = True
            raw_time = 0.0
        else:
            try:
                # Auto-decimal insertion if enabled and no decimal point present
                if self.auto_decimal and '.' not in raw_str:
                     # Need at least 3 chars to have "XXY" -> "XX.Y"
                     # e.g. 2532 -> 25.32, 253 -> 25.3, 25 -> 25.0
                     # If user enters 2 digits, assume 25.00? 
                     # Spec says: "decimal after first two digits"
                     if len(raw_str) > 2:
                         raw_str = raw_str[:2] + '.' + raw_str[2:]
                
                raw_time = float(raw_str)
            except ValueError:
                print(f"Invalid raw time: {raw_str}")
                return

        # Get shooter ID (if we just have alias string)
        shooter_id = self.current_shooter_id
        if alias != self.current_shooter_alias or not shooter_id:
            shooter = self.db.get_shooter_by_alias(alias)
            if not shooter:
                print(f"Shooter '{alias}' not found")
                return
            shooter_id = shooter['shooter_id']
        
        # Get stage ID
        stages = self.db.get_match_stages(self.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == self.current_stage), None)
        if not stage:
            print(f"Stage {self.current_stage} not found")
            return
        
        # Check if shooter already has MDQ
        mdq_status = self.db.is_shooter_mdq(self.current_match_id, shooter_id)
        if mdq_status and not is_mdq:
            print(f"\033[91mERROR: {alias} has MDQ from Stage {mdq_status['mdq_stage']}. No further scoring allowed.\033[0m")
            return
            
        # Check for existing score
        existing_score = self.db.get_shooter_stage_score(self.current_match_id, shooter_id, stage['stage_id'])
        changed_by = None
        
        if existing_score:
            print(f"\nWARNING: Shooter '{alias}' already has a score for Stage {self.current_stage}:")
            print(f"  Current: {existing_score['stage_total']:.2f} (Raw: {existing_score['raw_time']}, M: {existing_score['misses']}, P: {existing_score['penalties']}, B: {existing_score['bonus']})")
            
            confirm = input("Do you want to OVERWRITE this score? (y/N) ")
            if confirm.lower() != 'y':
                print("Score update cancelled.")
                return
                
            changed_by = input("Who is changing this score? ")
            if not changed_by:
                changed_by = "Anonymous"

        # Prompt for audit info on SDQ/MDQ/DNF
        dq_reason = None
        dq_changed_by = None
        if is_sdq or is_mdq or is_dnf:
            if is_mdq:
                dq_type = "MDQ"
                color = "\033[91m"
            elif is_sdq:
                dq_type = "SDQ"
                color = "\033[91m"
            else:
                dq_type = "DNF"
                color = "\033[93m"
            print(f"{color}*** {dq_type} for {alias} ***\033[0m")
            dq_reason = input(f"Reason for {dq_type}: ").strip()
            dq_changed_by = input("Your name: ").strip()
            if not dq_changed_by:
                dq_changed_by = "Anonymous"
            # Use DQ info for changed_by if not already set from score overwrite
            if not changed_by:
                changed_by = dq_changed_by

        # Handle MDQ - clears all scores and sets total to 999
        if is_mdq:
            try:
                self.db.set_shooter_mdq(
                    self.current_match_id, shooter_id, self.current_stage,
                    reason=dq_reason, changed_by=dq_changed_by
                )
                print(f"\033[91m*** MDQ: {alias} is disqualified for the entire match ***\033[0m")
                print(f"\033[91m*** All scores cleared. Match total: 999 ***\033[0m")
                return
            except Exception as e:
                print(f"Error setting MDQ: {e}")
                return

        # Save score (for non-MDQ cases)
        try:
            self.db.score_stage(
                self.current_match_id, shooter_id, stage['stage_id'],
                raw_time, misses, penalties, bonus, is_sdq, is_dnf,
                changed_by=changed_by,
                notes=dq_reason if (is_sdq or is_dnf) else None,
                source='cli'
            )
            try:
                backup.maybeAutoBackup(self.db, reason='auto')
            except Exception:
                pass
            
            # Calculate total for display (see scoring_rules.py)
            if is_sdq or is_dnf:
                num_shots = stage.get('num_shots', 24) or 24
                total = scoring_rules.dqStageTotal(num_shots)
            else:
                total = scoring_rules.stageTotal(raw_time, misses, penalties, bonus)
            
            score_display = f"Scored {alias}: {total:.2f} (Raw: {raw_str}, M: {misses}, P: {penalties}, B: {bonus})"
            if is_sdq:
                print(f"\033[91m{score_display}\033[0m")
            elif is_dnf:
                print(f"\033[93m{score_display}\033[0m")
            else:
                print(score_display)
            
            # Auto-advance to next unscored shooter if enabled
            if self.auto_advance:
                self._auto_advance_to_next()
            
        except Exception as e:
            print(f"Error saving score: {e}")

    def _auto_advance_to_next(self):
        """Helper to advance to next unscored shooter (silent version of do_next)"""
        stages = self.db.get_match_stages(self.current_match_id)
        stage = next((s for s in stages if s['stage_number'] == self.current_stage), None)
        if not stage:
            return
            
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        if not roster:
            return
        
        # Start searching after current shooter
        start_idx = 0
        if self.current_shooter_id:
            for i, r in enumerate(roster):
                if r['shooter_id'] == self.current_shooter_id:
                    start_idx = i + 1
                    break
        
        # Search for next unscored
        search_sequence = list(range(start_idx, len(roster))) + list(range(0, start_idx))
        
        for i in search_sequence:
            r = roster[i]
            score = self.db.get_shooter_stage_score(self.current_match_id, r['shooter_id'], stage['stage_id'])
            if not score:
                self.current_shooter_id = r['shooter_id']
                self.current_shooter_alias = r['alias']
                self._update_prompt()
                idx = i + 1
                print(f"-> Next: {r['alias']} (#{idx})")
                return
        
        # All shooters scored - offer to advance to next stage
        print("\033[92m*** All shooters scored for Stage {self.current_stage}! ***\033[0m".format(self=self))
        
        # Check if there's a next stage
        next_stage_num = self.current_stage + 1
        next_stage = next((s for s in stages if s['stage_number'] == next_stage_num), None)
        
        if next_stage:
            confirm = input(f"Advance to Stage {next_stage_num}? (Y/n) ")
            if confirm.lower() in ['', 'y', 'yes']:
                self.do_next_stage("")
        else:
            print("\033[92m*** This was the final stage! All stages complete. ***\033[0m")

    def complete_score(self, text, line, begidx, endidx):
        if not self.current_match_id:
            return []
            
        roster = self.db.get_posse_roster(self.current_match_id, self.current_posse)
        aliases = [r['alias'] for r in roster]
        
        # Parse line to determine context
        # line example: "score John W"
        command_part = line.split()[0]
        cmd_end_idx = len(command_part)
        
        # Extract prefix (part of alias already typed)
        # Note: begidx is the start of the current word (text)
        prefix_text = line[cmd_end_idx:begidx].lstrip()
        
        # Full search string is prefix + text
        search_str = prefix_text + text
        
        matches = []
        for alias in aliases:
            if alias.lower().startswith(search_str.lower()):
                # Return the part of alias that replaces 'text'
                matches.append(alias[len(prefix_text):])
                
        return matches

    def do_export(self, arg):
        """Export to CSV: export [match_id_or_name]"""
        import os, shutil
        match_id = self._resolve_match_arg(arg)
            
        if not match_id:
            print("No match selected or found. Use 'export <match_id_or_name>' or select a match first.")
            return
        try:
            output_file = self.db.export_to_csv(match_id)
            local_path = os.path.abspath(output_file)
            print(f"Exported to {local_path}")
            
            # Try to also copy to Downloads
            downloads_dir = self._get_downloads_dir()
            if downloads_dir:
                dest = os.path.join(downloads_dir, os.path.basename(local_path))
                shutil.copy2(local_path, dest)
                print(f"Copied to {dest}")
        except Exception as e:
            print(f"Error exporting: {e}")
        
    def do_export_posse(self, arg):
        """
        Export scores for a specific posse: export_posse <posse_number>
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            # Default to current posse
            posse = self.current_posse
        else:
            try:
                posse = int(arg)
            except ValueError:
                print("Invalid posse number")
                return
                
        try:
            import os, shutil
            output_file = self.db.export_to_csv(self.current_match_id, posse_number=posse)
            local_path = os.path.abspath(output_file)
            print(f"Exported Posse {posse} to {local_path}")
            
            downloads_dir = self._get_downloads_dir()
            if downloads_dir:
                dest = os.path.join(downloads_dir, os.path.basename(local_path))
                shutil.copy2(local_path, dest)
                print(f"Copied to {dest}")
        except Exception as e:
            print(f"Error exporting posse: {e}")

    def do_export_email_list(self, arg):
        """
        Export semicolon-separated email list: export_email_list
        Output file: <MatchName>_email_list.txt
        Paste the contents directly into the recipients field of your email program.
        """
        if not self.current_match_id:
            print("No match selected")
            return
        
        import os
        try:
            match = self.db.get_match(self.current_match_id)
            match_name = match['match_name'].replace(' ', '_')
            filename = f"{match_name}_email_list.txt"
            
            roster = self.db.get_posse_roster(self.current_match_id, posse_number=None)
            
            emails = []
            for r in roster:
                shooter = self.db.get_shooter(r['shooter_id'])
                if shooter and shooter.get('email'):
                    emails.append(shooter['email'])
            
            if not emails:
                print("No shooters have email addresses set.")
                print("Use 'edit_shooter <alias>' to add emails.")
                return
            
            email_list = "; ".join(emails)
            with open(filename, 'w') as f:
                f.write(email_list + "\n")
            
            local_path = os.path.abspath(filename)
            print(f"Exported {len(emails)} email addresses to {local_path}")
            print(f"Contents: {email_list}")
            
            downloads_dir = self._get_downloads_dir()
            if downloads_dir:
                import shutil
                dest = os.path.join(downloads_dir, filename)
                shutil.copy2(local_path, dest)
                print(f"Copied to {dest}")
        except Exception as e:
            print(f"Error exporting email list: {e}")

    def do_send_results(self, arg):
        """
        Email match results to all participants: send_results [dry|test <email>]
        
        Sends overall standings in the email body, with full stage-by-stage
        results attached as a text file.
        
        Options:
          send_results          - Send to all participants with email addresses
          send_results dry      - Preview what would be sent (no emails sent)
          send_results test joe@example.com - Send to a single test address
        
        Requires environment variables:
          EMAIL_USER     - Your email address (sender)
          EMAIL_PASSWORD - Your email password or app-specific password
        """
        if not self.current_match_id:
            print("No match selected")
            return
        
        import smtplib
        import os
        import time
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.base import MIMEBase
        from email import encoders
        
        senderEmail = os.environ.get('EMAIL_USER')
        senderPassword = os.environ.get('EMAIL_PASSWORD')
        
        # Load from database if not in environment
        if not senderEmail:
            senderEmail = self.db.getSetting('email_user')
            senderPassword = self.db.getSetting('email_password')
            if senderEmail and senderPassword:
                os.environ['EMAIL_USER'] = senderEmail
                os.environ['EMAIL_PASSWORD'] = senderPassword
        
        # Parse arguments
        parts = arg.strip().split()
        dryRun = False
        testEmail = None
        
        if parts:
            if parts[0].lower() == 'dry':
                dryRun = True
            elif parts[0].lower() == 'test' and len(parts) > 1:
                testEmail = parts[1]
        
        if not dryRun and not senderEmail:
            print("Error: Email credentials not configured.")
            print("Set with: set_email your_email@gmail.com your_app_password")
            print("\nUse 'send_results dry' to preview without sending.")
            return
        
        if not dryRun and not senderPassword:
            print("Error: Email password not configured.")
            print("Set with: set_email your_email@gmail.com your_app_password")
            return
        
        try:
            match = self.db.get_match(self.current_match_id)
            results = self.db.get_match_results(self.current_match_id)
            stages = self.db.get_match_stages(self.current_match_id)
            
            if not results:
                print("No results to send - no scores recorded yet.")
                return
            
            # Build recipient list
            if testEmail:
                recipients = [('TEST', testEmail)]
                print(f"Test mode: sending to {testEmail} only")
            else:
                roster = self.db.get_posse_roster(self.current_match_id, posse_number=None)
                recipients = []
                for r in roster:
                    alias = r['alias']
                    email = None
                    shooter = self.db.get_shooter(r['shooter_id'])
                    if shooter and shooter.get('email'):
                        email = shooter['email']
                    else:
                        shadow = self.db.get_shadow_shooter_by_alias(alias)
                        if shadow and shadow.get('email'):
                            email = shadow['email']
                    if email:
                        recipients.append((alias, email))
            
            if not recipients:
                print("No participants have email addresses.")
                print("Use 'edit_shooter <alias>' to add emails,")
                print("or load a shadow registry with email addresses.")
                return
            
            print(f"\nMatch: {match['match_name']} ({match['match_date']})")
            print(f"Found {len(recipients)} recipient(s):")
            for alias, email in recipients:
                print(f"  {alias}: {email}")
            
            # Generate summary text for email body
            summaryLines = []
            summaryLines.append("=" * 65)
            summaryLines.append(f"  {match['match_name']}")
            summaryLines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
            summaryLines.append("=" * 65)
            summaryLines.append("")
            summaryLines.append("OVERALL STANDINGS")
            summaryLines.append("-" * 65)
            summaryLines.append(f"{'Rank':<5} {'Shooter':<22} {'Total':>9} {'Misses':>7} {'Proc':>5}")
            summaryLines.append("-" * 65)
            for rank, r in enumerate(results, 1):
                alias = r['alias'][:21]
                total = f"{r['match_total_time']:.2f}"
                summaryLines.append(f"{rank:<5} {alias:<22} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
            summaryLines.append("-" * 65)
            
            # Clean shooters
            cleanShooters = []
            for r in results:
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(self.current_match_id, r['shooter_id'])):
                        cleanShooters.append(r['alias'])
            if cleanShooters:
                summaryLines.append("")
                summaryLines.append("CLEAN SHOOTERS (No Misses or Penalties)")
                summaryLines.append("-" * 40)
                for alias in cleanShooters:
                    summaryLines.append(f"  {alias}")
                summaryLines.append(f"Total: {len(cleanShooters)} clean shooter(s)")
            
            summaryLines.append("")
            summaryLines.append("Full stage-by-stage results attached.")
            summaryLines.append("")
            summaryLines.append("Thank you for participating!")
            summaryText = '\n'.join(summaryLines)
            
            # Generate full results text for attachment
            fullLines = []
            fullLines.append("=" * 78)
            fullLines.append(f"  {match['match_name']}")
            fullLines.append(f"  Date: {match['match_date']}    Stages: {len(stages)}")
            fullLines.append("=" * 78)
            fullLines.append("")
            fullLines.append("OVERALL STANDINGS")
            fullLines.append("-" * 78)
            fullLines.append(f"{'Rank':<5} {'Shooter':<22} {'Posse':<6} {'Total':>9} {'Misses':>7} {'Proc':>5}")
            fullLines.append("-" * 78)
            for rank, r in enumerate(results, 1):
                alias = r['alias'][:21]
                total = f"{r['match_total_time']:.2f}"
                fullLines.append(f"{rank:<5} {alias:<22} {r['posse_number']:<6} {total:>9} {r['match_total_misses']:>7} {r['match_total_penalties']:>5}")
            fullLines.append("")
            fullLines.append("")
            fullLines.append("STAGE RESULTS")
            fullLines.append("-" * 78)
            for stage in stages:
                fullLines.append("")
                fullLines.append(f"Stage {stage['stage_number']}: {stage['stage_name'] or ''}")
                fullLines.append(f"{'Rank':<5} {'Shooter':<22} {'Raw':>8} {'M':>3} {'P':>3} {'B':>3} {'Total':>9}")
                fullLines.append("-" * 58)
                stageResults = self.db.get_stage_results(self.current_match_id, stage['stage_number'])
                for rank, sr in enumerate(stageResults, 1):
                    score = self.db.get_shooter_stage_score(self.current_match_id, sr['shooter_id'], stage['stage_id'])
                    if score:
                        alias = sr['alias'][:21]
                        if score.get('is_sdq'):
                            rawStr = "SDQ"
                        elif score.get('is_dnf'):
                            rawStr = "DNF"
                        else:
                            rawStr = f"{score['raw_time']:.2f}"
                        totalStr = f"{score['stage_total']:.2f}"
                        fullLines.append(f"{rank:<5} {alias:<22} {rawStr:>8} {score['misses']:>3} {score['penalties']:>3} {score['bonus']:>3} {totalStr:>9}")
            
            # Clean shooters in full results too
            if cleanShooters:
                fullLines.append("")
                fullLines.append("")
                fullLines.append("CLEAN SHOOTERS (No Misses or Penalties)")
                fullLines.append("-" * 40)
                for alias in cleanShooters:
                    fullLines.append(f"  {alias}")
                fullLines.append(f"Total: {len(cleanShooters)} clean shooter(s)")
            
            fullLines.append("")
            fullLines.append("=" * 78)
            fullLines.append(f"  Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
            fullLines.append("=" * 78)
            fullText = '\n'.join(fullLines)
            
            # Email subject and attachment name
            subject = f"Match Results: {match['match_name']}, {match['match_date']}"
            safeName = match['match_name'].replace(' ', '_').replace('/', '-')
            attachmentName = f"{safeName}_results.txt"
            
            if dryRun:
                print(f"\n--- DRY RUN (no emails will be sent) ---")
                print(f"Subject: {subject}")
                print(f"Attachment: {attachmentName}")
                print(f"\nEmail body (summary):")
                print(summaryText)
                print(f"\n--- Attachment preview (first 500 chars): ---")
                print(fullText[:500] + "...")
                return
            
            # Send emails
            print(f"\nConnecting to SMTP server...")
            server = smtplib.SMTP("smtp.gmail.com", 587)
            server.starttls()
            server.login(senderEmail, senderPassword)
            print("Login successful.")
            
            sentCount = 0
            failed = []
            
            for alias, email in recipients:
                try:
                    print(f"Sending to {alias} <{email}>...")
                    
                    msg = MIMEMultipart()
                    msg['From'] = senderEmail
                    msg['To'] = email
                    msg['Subject'] = subject
                    
                    msg.attach(MIMEText(summaryText, 'plain'))
                    
                    attachment = MIMEBase('text', 'plain')
                    attachment.set_payload(fullText.encode('utf-8'))
                    encoders.encode_base64(attachment)
                    attachment.add_header(
                        'Content-Disposition',
                        f'attachment; filename="{attachmentName}"'
                    )
                    msg.attach(attachment)
                    
                    server.send_message(msg)
                    print(f"  Sent successfully.")
                    sentCount += 1
                    
                    time.sleep(2)
                    
                except Exception as e:
                    print(f"  Failed: {e}")
                    failed.append((alias, email, str(e)))
            
            server.quit()
            print(f"\nSent: {sentCount}/{len(recipients)}")
            if failed:
                print("Failed:")
                for alias, email, error in failed:
                    print(f"  {alias} <{email}>: {error}")
            
        except smtplib.SMTPAuthenticationError as e:
            print("Gmail rejected the login. Use a 16-character Google App Password,")
            print("not your normal Gmail password (see docs/EMAIL_SETUP.md).")
            print(f"Details: {e}")
        except Exception as e:
            print(f"Error sending results: {e}")

    def do_set_email(self, arg):
        """
        Set email credentials for this session: set_email <user> <password>
        
        Sets EMAIL_USER and EMAIL_PASSWORD environment variables so
        send_results can send email without pre-configuring the shell.
        
        Usage:
          set_email myname@gmail.com myAppPassword
          set_email                    Show current email config status
        
        For Gmail, use an App Password (not your regular password):
          https://myaccount.google.com/apppasswords
        """
        import os
        
        parts = arg.strip().split()
        if not parts:
            user = os.environ.get('EMAIL_USER') or self.db.getSetting('email_user')
            if user:
                pw = os.environ.get('EMAIL_PASSWORD') or self.db.getSetting('email_password')
                print(f"EMAIL_USER: {user}")
                print(f"EMAIL_PASSWORD: {'***' if pw else '(not set)'}")
            else:
                print("Email credentials not configured.")
                print("Usage: set_email <your_email> <your_app_password>")
            return
        
        if len(parts) < 2:
            print("Usage: set_email <email_address> <app_password>")
            return
        
        os.environ['EMAIL_USER'] = parts[0]
        os.environ['EMAIL_PASSWORD'] = parts[1]
        self.db.setSetting('email_user', parts[0])
        self.db.setSetting('email_password', parts[1])
        print(f"Email configured: {parts[0]}")
        print("Credentials saved. Use 'send_results' to email match results.")

    def do_export_text_results(self, arg):
        """
        Export results as formatted text file: export_text_results [filename]
        Suitable for printing on 8.5x11" paper or viewing without horizontal scroll.
        Default filename: <match_name>_results.txt
        """
        import os
        match_id = self._resolve_match_arg(None)
        if not match_id:
            print("No match selected")
            return
        
        try:
            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            
            # Default filename
            if arg.strip():
                filename = arg.strip()
            else:
                safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
                filename = f"{safe_name}_results.txt"
            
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
                
                stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
                
                for rank, sr in enumerate(stage_results, 1):
                    score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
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
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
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
            lines.append(f"  Generated: {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}")
            lines.append("=" * 78)
            
            # Write file
            with open(filename, 'w') as f:
                f.write('\n'.join(lines))
            
            local_path = os.path.abspath(filename)
            print(f"Exported results to {local_path}")
            
            downloads_dir = self._get_downloads_dir()
            if downloads_dir:
                import shutil
                dest = os.path.join(downloads_dir, os.path.basename(local_path))
                shutil.copy2(local_path, dest)
                print(f"Copied to {dest}")
            
        except Exception as e:
            print(f"Error exporting results: {e}")

    def do_print_results(self, arg):
        """
        Print match results: print_results [summary|full|category] [bt|wifi|file|usb|cups]
        
        Shortcuts for specific printers:
          thermal_print [mode]   - USB thermal (ESC/POS)
          cups_print [mode]      - CUPS printer (USB/WiFi/network)
          bt_print [mode]        - Bluetooth thermal
        
        This command accepts: bt, wifi, file, usb, cups
        """
        if not arg:
            self.do_thermal_print(arg)
            return
        
        args_lower = arg.strip().lower()
        if 'cups' in args_lower:
            mode_arg = args_lower.replace('cups', '').strip()
            self.do_cups_print(mode_arg)
        elif 'usb' in args_lower:
            mode_arg = args_lower.replace('usb', '').strip()
            self.do_thermal_print(mode_arg)
        else:
            self.do_print_results_legacy(arg)

    def do_print_results_to_thermal_printer(self, arg):
        """Alias for print_results"""
        self.do_print_results(arg)

    def do_print_results_legacy(self, arg):
        """
        Print match results to 48mm thermal printer (USB, Bluetooth, WiFi, or file).
        Usage: print_results [summary|full|category] [bt|wifi|file]
          summary  - Overall standings only (default)
          full     - Include stage-by-stage results
          category - Results grouped by shooting category
          bt       - Use Bluetooth instead of USB
          wifi     - Use WiFi network printer (direct TCP to port 9100)
          file     - Output to thermal_print.txt (for Termux or manual printing)
        
        For WiFi printing, first configure your printer IP:
          set_wifi_printer 192.168.1.100
        """
        match_id = self._resolve_match_arg(None)
        if not match_id:
            print("No match selected")
            return
        
        args = arg.strip().lower().split() if arg else []
        mode = "summary"
        use_bluetooth = False
        use_wifi = False
        use_file = False
        
        for a in args:
            if a in ["summary", "full", "category"]:
                mode = a
            elif a in ["bt", "bluetooth"]:
                use_bluetooth = True
            elif a in ["wifi", "network", "net"]:
                use_wifi = True
            elif a in ["file", "txt"]:
                use_file = True
        
        if not use_file and not use_wifi:
            try:
                if use_bluetooth:
                    from escpos.printer import Serial
                else:
                    from escpos.printer import Usb
            except ImportError:
                print("Error: python-escpos library not installed.")
                if use_bluetooth:
                    print("Install with: pip install python-escpos pyserial")
                else:
                    print("Install with: pip install python-escpos pyusb")
                    print("Also install system library: sudo apt install libusb-1.0-0-dev")
                print("\nTip: Use 'wifi' for network printers or 'file' for text output:")
                print("  print_results_to_thermal_printer wifi")
                print("  print_results_to_thermal_printer file")
                return
        
        try:
            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            
            # 48mm printer = ~32 chars per line
            W = 32
            
            lines = []
            
            # Header
            lines.append("=" * W)
            # Center match name
            name = match['match_name'][:W]
            lines.append(name.center(W))
            lines.append(match['match_date'].center(W))
            lines.append("=" * W)
            lines.append("")
            
            # Overall standings
            lines.append("OVERALL STANDINGS")
            lines.append("-" * W)
            lines.append(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
            lines.append("-" * W)
            
            for rank, r in enumerate(results, 1):
                alias = r['alias'][:16]
                total = f"{r['match_total_time']:.2f}"
                lines.append(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
            
            lines.append("-" * W)
            
            # Stage results if full mode
            if mode == "full":
                lines.append("")
                lines.append("STAGE RESULTS")
                
                for stage in stages:
                    lines.append("")
                    stage_name = f"Stage {stage['stage_number']}"
                    lines.append(stage_name.center(W))
                    lines.append(f"{'Rk':<3}{'Shooter':<15}{'Raw':>7}{'Tot':>7}")
                    lines.append("-" * W)
                    
                    stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
                    
                    for rank, sr in enumerate(stage_results, 1):
                        score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
                        if score:
                            alias = sr['alias'][:14]
                            
                            if score.get('is_sdq'):
                                raw_str = "SDQ"
                            elif score.get('is_dnf'):
                                raw_str = "DNF"
                            else:
                                raw_str = f"{score['raw_time']:.2f}"
                            
                            total_str = f"{score['stage_total']:.2f}"
                            lines.append(f"{rank:<3}{alias:<15}{raw_str:>7}{total_str:>7}")
            
            # Clean Shooters
            clean_shooters = []
            for r in results:
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
                        clean_shooters.append(r['alias'])
            
            if clean_shooters:
                lines.append("")
                lines.append("CLEAN SHOOTERS")
                lines.append("(No Misses/Penalties)")
                lines.append("-" * W)
                for alias in clean_shooters:
                    lines.append(f"  {alias[:28]}")
                lines.append(f"Total: {len(clean_shooters)}")
            
            # Category results
            if mode == "category":
                lines.append("")
                lines.append("CATEGORY STANDINGS")
                lines.append("=" * W)
                
                # Group by category
                categories = {}
                for r in results:
                    cat = r.get('category') or 'Unassigned'
                    if cat not in categories:
                        categories[cat] = []
                    categories[cat].append(r)
                
                for cat_name in sorted(categories.keys()):
                    cat_results = categories[cat_name]
                    lines.append("")
                    lines.append(cat_name.upper().center(W))
                    lines.append("-" * W)
                    lines.append(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
                    lines.append("-" * W)
                    
                    for rank, r in enumerate(cat_results, 1):
                        alias = r['alias'][:16]
                        total = f"{r['match_total_time']:.2f}"
                        lines.append(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
                    
                    lines.append("")
            
            lines.append("")
            lines.append("=" * W)
            lines.append("")
            lines.append("")
            
            # Output to file or printer
            if use_file:
                # Output to text file for manual printing
                safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
                filename = f"{safe_name}-therm.txt"
                with open(filename, 'w') as f:
                    for line in lines:
                        f.write(line + "\n")
                print(f"Output written to {filename}")
                print("You can print this file using your preferred method.")
            elif use_wifi:
                # Network printing using lpr command (for standard 8.5x11 printers)
                import subprocess
                import tempfile
                import os
                
                # Get printer name from config
                config_file = os.path.join(os.path.dirname(__file__) or '.', '.wifi_printer')
                
                if not os.path.exists(config_file):
                    print("Network printer not configured.")
                    print("Use: set_wifi_printer <printer_name>")
                    return
                
                with open(config_file, 'r') as f:
                    printer_name = f.read().strip()
                
                # Create formatted output for standard 8.5x11 paper
                # Use wider format (80 chars) for standard printers
                W = 70
                full_lines = []
                
                # Header
                full_lines.append("")
                full_lines.append("=" * W)
                full_lines.append(match['match_name'].center(W))
                full_lines.append(match['match_date'].center(W))
                full_lines.append("=" * W)
                full_lines.append("")
                
                # Overall standings
                full_lines.append("OVERALL STANDINGS")
                full_lines.append("-" * W)
                full_lines.append(f"{'Rank':<6}{'Shooter':<25}{'Total':>10}{'Misses':>8}{'Penalties':>10}")
                full_lines.append("-" * W)
                
                for rank, r in enumerate(results, 1):
                    alias = r['alias'][:24]
                    total = f"{r['match_total_time']:.2f}"
                    full_lines.append(f"{rank:<6}{alias:<25}{total:>10}{r['match_total_misses']:>8}{r['match_total_penalties']:>10}")
                
                full_lines.append("-" * W)
                full_lines.append(f"Total Shooters: {len(results)}")
                
                # Stage results if full mode
                if mode == "full":
                    full_lines.append("")
                    full_lines.append("")
                    full_lines.append("STAGE RESULTS")
                    full_lines.append("=" * W)
                    
                    for stage in stages:
                        full_lines.append("")
                        full_lines.append(f"Stage {stage['stage_number']}: {stage.get('stage_name', '')}".center(W))
                        full_lines.append(f"{'Rank':<6}{'Shooter':<20}{'Raw':>10}{'M':>5}{'P':>5}{'B':>5}{'Total':>10}")
                        full_lines.append("-" * W)
                        
                        stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
                        
                        for rank, sr in enumerate(stage_results, 1):
                            score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
                            if score:
                                alias = sr['alias'][:19]
                                
                                if score.get('is_sdq'):
                                    raw_str = "SDQ"
                                elif score.get('is_dnf'):
                                    raw_str = "DNF"
                                else:
                                    raw_str = f"{score['raw_time']:.2f}"
                                
                                total_str = f"{score['stage_total']:.2f}"
                                full_lines.append(f"{rank:<6}{alias:<20}{raw_str:>10}{score['misses']:>5}{score['penalties']:>5}{score['bonus']:>5}{total_str:>10}")
                
                # Category results
                if mode == "category":
                    full_lines.append("")
                    full_lines.append("")
                    full_lines.append("CATEGORY STANDINGS")
                    full_lines.append("=" * W)
                    
                    # Group by category
                    categories = {}
                    for r in results:
                        cat = r.get('category') or 'Unassigned'
                        if cat not in categories:
                            categories[cat] = []
                        categories[cat].append(r)
                    
                    for cat_name in sorted(categories.keys()):
                        cat_results = categories[cat_name]
                        full_lines.append("")
                        full_lines.append(f"  {cat_name.upper()}")
                        full_lines.append(f"  {'-' * (W-4)}")
                        full_lines.append(f"  {'Rank':<6}{'Shooter':<25}{'Total':>10}{'M':>6}{'P':>6}")
                        
                        for rank, r in enumerate(cat_results, 1):
                            alias = r['alias'][:24]
                            total = f"{r['match_total_time']:.2f}"
                            full_lines.append(f"  {rank:<6}{alias:<25}{total:>10}{r['match_total_misses']:>6}{r['match_total_penalties']:>6}")
                        full_lines.append("")
                
                # Clean shooters
                if clean_shooters:
                    full_lines.append("")
                    full_lines.append("CLEAN SHOOTERS (No Misses/Penalties)")
                    full_lines.append("-" * W)
                    for alias in clean_shooters:
                        full_lines.append(f"  {alias}")
                    full_lines.append(f"Total Clean: {len(clean_shooters)}")
                
                full_lines.append("")
                full_lines.append("=" * W)
                full_lines.append("")
                
                # Write to temp file and print via lpr
                with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
                    for line in full_lines:
                        f.write(line + "\n")
                    temp_file = f.name
                
                try:
                    print(f"Sending to printer: {printer_name}...")
                    result = subprocess.run(
                        ['lpr', '-P', printer_name, temp_file],
                        capture_output=True, text=True, timeout=30
                    )
                    
                    if result.returncode == 0:
                        print("Results sent to printer successfully!")
                    else:
                        print(f"Print error: {result.stderr}")
                        
                except FileNotFoundError:
                    # lpr not available - save file instead
                    safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
                    output_file = f"{safe_name}_results.txt"
                    import shutil
                    shutil.copy(temp_file, output_file)
                    print(f"'lpr' command not available.")
                    print(f"Results saved to: {output_file}")
                    print("You can print this file manually.")
                except subprocess.TimeoutExpired:
                    print("Error: Print command timed out.")
                except Exception as e:
                    print(f"Print error: {e}")
                finally:
                    try:
                        os.unlink(temp_file)
                    except:
                        pass
            elif use_bluetooth:
                # Bluetooth printing - direct serial with pyserial
                import os
                
                try:
                    import serial
                except ImportError:
                    print("Error: pyserial not installed.")
                    print("Install with: pip install pyserial")
                    return
                
                # Get device from config or use default
                config_file = os.path.join(os.path.dirname(__file__) or '.', '.bt_printer')
                if os.path.exists(config_file):
                    with open(config_file, 'r') as f:
                        config = f.read().strip()
                    if ':' in config:
                        bt_device, baud_str = config.split(':', 1)
                        baudrate = int(baud_str)
                    else:
                        bt_device = config
                        baudrate = 9600
                else:
                    # Try common defaults
                    baudrate = 9600
                    bt_device = None
                    for dev in ['/dev/rfcomm0', '/dev/ttyUSB0']:
                        if os.path.exists(dev):
                            bt_device = dev
                            break
                    
                    if not bt_device:
                        print("Bluetooth printer not configured.")
                        print("Use: set_bt_printer <device_path>")
                        print("Example: set_bt_printer /dev/rfcomm0")
                        return
                
                if not os.path.exists(bt_device):
                    print(f"Error: Device {bt_device} not found.")
                    print("Make sure printer is paired and connected.")
                    return
                
                print(f"Connecting to Bluetooth printer at {bt_device}...")
                
                try:
                    # ESC/POS commands
                    ESC = b'\x1b'
                    GS = b'\x1d'
                    INIT = ESC + b'@'
                    CUT = GS + b'V\x00'
                    
                    ser = serial.Serial(bt_device, baudrate, timeout=5)
                    
                    # Send initialize
                    ser.write(INIT)
                    
                    # Send each line
                    for line in lines:
                        ser.write((line + "\n").encode('utf-8', errors='replace'))
                    
                    # Cut paper
                    ser.write(CUT)
                    
                    ser.close()
                    print("Results printed successfully via Bluetooth!")
                    
                except serial.SerialException as e:
                    print(f"Serial error: {e}")
                    print("Make sure printer is powered on and paired.")
            else:
                # USB printing with python-escpos
                print("Connecting to USB thermal printer...")
                try:
                    from escpos.printer import Usb
                    # Common USB thermal printer VID/PID
                    p = Usb(0x6868, 0x0200)
                    
                    for line in lines:
                        p.text(line + "\n")
                    
                    p.cut()
                    p.close()
                    print("Results printed successfully.")
                except ImportError:
                    print("Error: python-escpos not installed for USB printing.")
                    print("Install with: pip install python-escpos pyusb")
                    print("\nAlternatives:")
                    print("  - Use 'bt' for Bluetooth: print_results_to_thermal_printer bt")
                    print("  - Use 'file' for text output: print_results_to_thermal_printer file")
            
        except Exception as e:
            print(f"Error: {e}")
            if not use_file:
                print("\nTroubleshooting:")
                if use_bluetooth:
                    print("1. Pair printer in Android/system Bluetooth settings")
                    print("2. Install: pip install python-escpos pyserial")
                    print("3. On Termux, device should appear as /dev/rfcomm0")
                    print("4. Make sure printer is powered on and paired")
                else:
                    print("1. Install USB libraries: pip install pyusb")
                    print("2. Install system library: sudo apt install libusb-1.0-0-dev")
                    print("3. Make sure printer is connected and powered on")
                    print("4. You may need udev rules for USB access without root")

    def do_merge_posse(self, arg):
        """
        Merge results from a CSV file into the current match: merge_posse <csv_file>
        Use this to consolidate scores from different posses.
        """
        if not self.current_match_id:
            print("No match selected")
            return
            
        if not arg:
            print("Usage: merge_posse <csv_file>")
            return
            
        csv_file = arg.strip()
        try:
            print(f"Merging {csv_file} into Match {self.current_match_id}...")
            report = self.db.merge_csv_into_match(self.current_match_id, csv_file)
            
            print("\nMerge Report:")
            print(f"- Shooters added: {len(report['shooters_added'])}")
            for s in report['shooters_added']:
                print(f"  + {s}")
            print(f"- Scores added: {report['scores_added']}")
            
            if report['conflicts']:
                print(f"\nCONFLICTS FOUND ({len(report['conflicts'])}):")
                for c in report['conflicts']:
                    print(f"  ! {c}")
                print("\nNote: Existing DB scores were KEPT. Edit manually to resolve.")
            else:
                print("- No conflicts found.")
                
        except Exception as e:
            print(f"Error merging file: {e}")

    def do_delete_match(self, arg):
        """Delete a match: delete_match <match_id_or_name>"""
        if not arg:
            print("Usage: delete_match <match_id_or_name>")
            return
            
        try:
            match_id = self._resolve_match_arg(arg)
            if not match_id:
                 print(f"Match '{arg}' not found")
                 return
            
            match = self.db.get_match(match_id)
            if not match:
                print(f"Match {match_id} not found.")
                return
                
            confirm = input(f"Are you sure you want to delete '{match['match_name']}'? (y/N) ")
            if confirm.lower() == 'y':
                self.db.delete_match(match_id)
                if self.current_match_id == match_id:
                    self.current_match_id = None
                    self.current_stage = 1
                    self.current_posse = 1
                    self.current_shooter_id = None
                    self.current_shooter_alias = None
                    self._update_prompt()
                print(f"Match {match_id} deleted.")
            else:
                print("Deletion cancelled.")
        except Exception as e:
            print(f"Error deleting match: {e}")

    # ========== Backup & Restore Commands ==========

    def _backupDir(self):
        return backup.backupDirFor(self.db.db_path)

    def do_backup(self, arg):
        """
        Create a safe online backup: backup [dest_path]
        With no argument, writes to backups/posse_scoring_manual_<timestamp>.db
        and rotates old automatic backups (keeps last N, default 10).
        """
        dest = arg.strip()
        try:
            if dest:
                path = backup.backupDb(self.db.db_path, dest)
            else:
                path = backup.autoBackup(self.db, reason='manual')
            size_kb = round(os.path.getsize(path) / 1024, 1) if os.path.exists(path) else 0
            print(f"Backup created: {path} ({size_kb} KB)")
        except Exception as e:
            print(f"Error creating backup: {e}")

    def do_list_backups(self, arg):
        """List available backups: list_backups"""
        files = backup.listBackups(self._backupDir())
        if not files:
            print(f"No backups found in {self._backupDir()}")
            return
        print(f"\nBackups in {self._backupDir()} ({len(files)}):")
        print("-" * 78)
        for idx, path in enumerate(files, 1):
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(path)).strftime('%Y-%m-%d %H:%M:%S')
                size_kb = round(os.path.getsize(path) / 1024, 1)
            except OSError:
                mtime, size_kb = '?', 0
            print(f"{idx:>3}  {os.path.basename(path):<44} {mtime}  {size_kb:>8} KB")
        print("-" * 78)
        print("Use 'restore <index|file>' to restore a backup.")

    def do_restore(self, arg):
        """
        Restore a backup into the live database: restore <index|file> [--yes]
        Options:
          --yes    skip the confirmation prompt
        A safety copy of the current database is made before restoring.
        """
        tokens = arg.split()
        yes = '--yes' in tokens or '-y' in tokens
        tokens = [t for t in tokens if t not in ('--yes', '-y')]
        if not tokens:
            print("Usage: restore <index|file> [--yes]")
            return
        target = tokens[0]
        files = backup.listBackups(self._backupDir())
        try:
            idx = int(target)
            if 1 <= idx <= len(files):
                backup_path = files[idx - 1]
            else:
                print(f"Index {idx} out of range (1-{len(files)}). Run list_backups.")
                return
        except ValueError:
            backup_path = target

        if not os.path.exists(backup_path):
            print(f"Backup not found: {backup_path}")
            return

        if not yes:
            confirm = input(
                f"Restore {backup_path} into {self.db.db_path}? Current data will be replaced. (y/N) ")
            if confirm.strip().lower() != 'y':
                print("Restore cancelled.")
                return

        try:
            self.db.close()
            safety = backup.restoreDb(backup_path, self.db.db_path)
            self.db.connect()
            print(f"Restored {self.db.db_path} from {backup_path}")
            if safety:
                print(f"Previous database saved to: {safety}")
            match_count = self.db.conn.execute(
                "SELECT COUNT(*) FROM matches").fetchone()[0]
            print(f"Database now contains {match_count} match(es).")
            if self.current_match_id:
                if not self.db.get_match(self.current_match_id):
                    self.current_match_id = None
                    print("Current match selection cleared (not present in restored DB).")
        except Exception as e:
            print(f"Error restoring backup: {e}")

    # ========== Match PIN (auth lite) ==========

    def do_set_pin(self, arg):
        """
        Set the match PIN: set_pin <4 digits>
        Optional 4-digit PIN on the match database. When set, every device
        serving the web UI prompts for it once (persistent unlock). The PIN
        travels to slave tablets with the seed. Set it on the master.
        """
        pin = arg.strip()
        if not isValidMatchPin(pin):
            print("Usage: set_pin <4 digits> (e.g. set_pin 4271)")
            return
        self.db.setSetting('match_pin', pin)
        print(f"Match PIN set to {pin}. Re-export the seed so slave tablets receive it.")

    def do_clear_pin(self, arg):
        """
        Clear the match PIN: clear_pin
        Turns the web PIN gate off for this database. Re-export the seed to
        remove the PIN from slave tablets.
        """
        self.db.setSetting('match_pin', '')
        print("Match PIN cleared. Web UI is open again. Re-export the seed for slaves.")

    def do_show_pin(self, arg):
        """
        Show whether a match PIN is set: show_pin
        """
        pin = self.db.getSetting('match_pin')
        if isValidMatchPin(pin):
            print(f"Match PIN: {pin}")
        else:
            print("Match PIN: not set (web UI is open)")

    def _outgoing_pin(self, override=None):
        """PIN to present to another device (explicit > master_pin > match_pin)."""
        if isValidMatchPin(override):
            return override
        for key in ('master_pin', 'match_pin'):
            v = self.db.getSetting(key)
            if isValidMatchPin(v):
                return v
        return None

    # ========== Seed & Merge DB Commands ==========

    def do_seed(self, arg):
        """
        Export a seed database for slave tablets: seed [output_file]
        Creates a copy of the current match database with scores stripped out.
        Slave tablets use this as their starting point before scoring.
        """
        if not self.current_match_id:
            print("No match selected")
            return

        import shutil
        import sqlite3

        match = self.db.get_match(self.current_match_id)
        safe_name = match['match_name'].replace(' ', '_').replace('/', '-')

        if arg.strip():
            seed_path = arg.strip()
        else:
            seed_path = f"seed_{safe_name}.db"

        # Use SQLite backup API - works correctly even with other open connections
        seed_conn = sqlite3.connect(seed_path)
        self.db.conn.backup(seed_conn)

        # Clear scores from the seed copy so slaves start fresh
        seed_conn.execute("DELETE FROM stage_scores")
        seed_conn.execute("UPDATE match_shooters SET match_total_time=0, match_total_misses=0, match_total_penalties=0")
        sanitizeSeedConnection(seed_conn)
        seed_conn.commit()

        # Verify the seed has data
        match_count = seed_conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        shooter_count = seed_conn.execute("SELECT COUNT(*) FROM match_shooters").fetchone()[0]
        seed_conn.close()

        if match_count == 0:
            print(f"ERROR: Seed file has no match data!")
            os.remove(seed_path)
            return

        print(f"Seed database exported: {seed_path}")
        print(f"  Match: {match['match_name']}")
        print(f"  Shooters: {shooter_count}")
        print(f"  Scores stripped. Send this file to posse leaders.")

        # Also copy to Downloads if available
        downloads_dir = self._get_downloads_dir()
        if downloads_dir:
            dest = os.path.join(downloads_dir, os.path.basename(seed_path))
            shutil.copy2(seed_path, dest)
            print(f"  Also saved to: {dest}")

    def do_export_db(self, arg):
        """
        Offline/USB export of the scored database: export_db [file]
        Writes a consistent snapshot (SQLite online backup) to the given file,
        or to Downloads/ (fallback: current directory) when no path is given.
        Use on a slave after scoring; carry the file to the master by USB/SD.
        """
        import sqlite3
        dest = arg.strip()
        if not dest:
            match = self.db.get_match(self.current_match_id) if self.current_match_id else None
            safe_name = match['match_name'].replace(' ', '_').replace('/', '-') if match else 'match'
            posse = self.db.getAssignedPosse()
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            prefix = f"posse{posse}" if posse else "scores"
            filename = f"{prefix}_{safe_name}_{stamp}.db"
            downloads = self._get_downloads_dir()
            dest = os.path.join(downloads or '.', filename)
        try:
            dst = sqlite3.connect(dest)
            self.db.conn.backup(dst)
            dst.close()
            size_kb = round(os.path.getsize(dest) / 1024, 1)
            print(f"Scored DB exported: {dest} ({size_kb} KB)")
            print("Carry this file to the master and run: import_db <file>")
        except Exception as e:
            print(f"Error exporting database: {e}")

    def do_import_db(self, arg):
        """
        Offline/USB import of a slave database: import_db <file>
        Copies the file into sync_uploads/ so list_merge_db / merge_db (or the
        master web Review & Merge page) can pick it up. No WiFi required.
        """
        src = arg.strip()
        if not src:
            print("Usage: import_db <path-to-slave.db>")
            return
        if not os.path.exists(src):
            print(f"File not found: {src}")
            return
        upload_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sync_uploads')
        os.makedirs(upload_dir, exist_ok=True)
        name = os.path.basename(src)
        if not name.endswith('.db'):
            name += '.db'
        dest = os.path.join(upload_dir, name)
        try:
            if os.path.abspath(src) != os.path.abspath(dest):
                shutil.copy2(src, dest)
            size_kb = round(os.path.getsize(dest) / 1024, 1)
            print(f"Imported {name} into sync_uploads/ ({size_kb} KB)")
            print("Run list_merge_db, then merge_db <#> to reconcile it.")
        except Exception as e:
            print(f"Error importing database: {e}")

    def _list_sync_uploads(self):
        """Return sorted list of .db files in sync_uploads/"""
        upload_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sync_uploads')
        if not os.path.isdir(upload_dir):
            return []
        db_files = [f for f in sorted(os.listdir(upload_dir)) if f.endswith('.db')]
        return [(os.path.join(upload_dir, f), f) for f in db_files]

    def do_list_merge_db(self, arg):
        """
        List slave databases available to merge: list_merge_db
        Shows .db files in sync_uploads/ with index numbers.
        Use the index number with merge_db instead of typing the full path.
        """
        entries = self._list_sync_uploads()
        if not entries:
            print("No databases found in sync_uploads/")
            return

        print(f"\nAvailable slave databases in sync_uploads/:")
        print(f"{'#':<4} {'Filename':<50} {'Size':>8}")
        print("-" * 65)
        for i, (fpath, fname) in enumerate(entries, 1):
            size_kb = round(os.path.getsize(fpath) / 1024, 1)
            print(f"{i:<4} {fname:<50} {size_kb:>6} KB")
        print(f"\nUse: merge_db <#> [# ...]  (e.g. merge_db 1 3)")

    def do_merge_db(self, arg):
        """
        Merge a slave database into the master: merge_db <#|file> [#|file ...]
        Accepts index numbers from list_merge_db or file paths.
        Imports scores from scored slave databases back into this master database.
        Walk-on shooters are shown for acceptance. Conflicts are reported.
        """
        if not self.current_match_id:
            print("No match selected")
            return

        if not arg.strip():
            print("Usage: merge_db <#|file> [#|file ...]")
            print("Run list_merge_db to see available databases with index numbers.")
            return

        import shutil
        from datetime import datetime

        entries = self._list_sync_uploads()
        raw_args = arg.strip().split()
        files = []
        for a in raw_args:
            try:
                idx = int(a)
                if 1 <= idx <= len(entries):
                    files.append(entries[idx - 1][0])
                else:
                    print(f"Index {idx} out of range (1-{len(entries)}). Run list_merge_db.")
                    return
            except ValueError:
                files.append(a)

        # Backup master before merge (WAL-safe online backup API)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{self.db.db_path}.{timestamp}.bak"
        backup.backupDb(self.db.db_path, backup_path)
        print(f"Backed up master DB to {backup_path}")

        total_scores = 0
        total_walkons = 0
        total_conflicts = 0

        for slave_file in files:
            if not os.path.exists(slave_file):
                print(f"\nSkipping {slave_file} (not found)")
                continue

            print(f"\nMerging {slave_file}...")
            report = self.db.mergeFromSlaveDb(slave_file, self.current_match_id)

            # Handle walk-on shooters
            if report['new_shooters']:
                print(f"  Walk-on shooters found: {len(report['new_shooters'])}")
                for ns in report['new_shooters']:
                    print(f"    {ns['alias']} ({ns.get('category', '?')})")
                    accept = input(f"    Accept {ns['alias']} into match? (Y/n) ")
                    if accept.lower() in ['', 'y', 'yes']:
                        self.db.acceptWalkonShooter(
                            self.current_match_id,
                            ns['alias'],
                            full_name=ns.get('full_name'),
                            sass_number=ns.get('sass_number'),
                            category=ns.get('category'),
                            posse_number=ns.get('posse_number', 1),
                            shooting_order=ns.get('shooting_order', 0)
                        )
                        total_walkons += 1
                        print(f"    Added {ns['alias']}")
                    else:
                        print(f"    Skipped {ns['alias']}")

                # Re-run merge now that walk-ons are accepted
                report = self.db.mergeFromSlaveDb(slave_file, self.current_match_id)

            print(f"  Scores added: {report['scores_added']}")
            total_scores += report['scores_added']

            # Handle conflicts
            if report['conflicts']:
                print(f"  Conflicts: {len(report['conflicts'])}")
                for c in report['conflicts']:
                    print(f"\n  Conflict: {c['alias']} Stage {c['stage_number']}")
                    print(f"    Master: {c['master']['raw_time']:.2f} / M:{c['master']['misses']} / P:{c['master']['penalties']} = {c['master']['stage_total']:.2f}")
                    print(f"    Slave:  {c['slave']['raw_time']:.2f} / M:{c['slave']['misses']} / P:{c['slave']['penalties']} = {c['slave']['stage_total']:.2f}")
                    choice = input(f"    Keep [M]aster or use [S]lave? (M/s) ")
                    if choice.lower() == 's':
                        self.db.applyConflictResolution(
                            self.current_match_id, c['alias'], c['stage_number'], c['slave']
                        )
                        print(f"    -> Using slave data")
                    else:
                        print(f"    -> Keeping master data")
                    total_conflicts += 1

            if report['errors']:
                print(f"  Errors:")
                for err in report['errors']:
                    print(f"    ! {err}")

        print(f"\nMerge Complete.")
        print(f"  Total scores added: {total_scores}")
        print(f"  Walk-ons accepted: {total_walkons}")
        print(f"  Conflicts resolved: {total_conflicts}")

    # ========== Network Seed & Merge Commands ==========

    def do_fetch_seed(self, arg):
        """
        Download seed database from master over WiFi: fetch_seed <master_ip> [port]
        Replaces this device's database with the seed from the master.
        Use on slave devices before scoring begins.
        """
        args = arg.strip().split()
        if not args:
            print("Usage: fetch_seed <master_ip> [port] [pin]")
            return

        master_ip = args[0]
        port = args[1] if len(args) > 1 else '5000'
        override_pin = args[2] if len(args) > 2 else None
        pin = self._outgoing_pin(override_pin)
        if isValidMatchPin(override_pin):
            self.db.setSetting('master_pin', override_pin)
        headers = {'X-Match-Pin': pin} if pin else {}

        import http.client
        import shutil
        import sqlite3

        print(f"Connecting to master at {master_ip}:{port}...")
        try:
            conn = http.client.HTTPConnection(master_ip, int(port), timeout=15)
            if headers:
                conn.request('GET', '/sync/download_seed', headers=headers)
            else:
                conn.request('GET', '/sync/download_seed')
            resp = conn.getresponse()

            if resp.status == 401:
                conn.close()
                print("Error: Master requires its 4-digit match PIN.")
                print("  Retry: fetch_seed <master_ip> [port] <pin>")
                return
            if resp.status != 200:
                body = resp.read().decode('utf-8', errors='replace')
                print(f"Error: Master returned {resp.status}: {body}")
                conn.close()
                return

            # Save to temp file
            db_path = os.path.abspath(self.db.db_path)
            tmp_path = db_path + '.seed_tmp'
            data = resp.read()
            conn.close()

            if not data:
                print("Error: Received empty file from master")
                return

            with open(tmp_path, 'wb') as f:
                f.write(data)

            # Validate the seed
            try:
                test_conn = sqlite3.connect(tmp_path)
                matches = test_conn.execute("SELECT match_name FROM matches").fetchall()
                test_conn.close()
                if not matches:
                    os.remove(tmp_path)
                    print("Error: Seed file contains no matches")
                    return
            except Exception as e:
                os.remove(tmp_path)
                print(f"Error: Invalid seed file: {e}")
                return

            # Check if existing database has scores that would be lost
            try:
                score_count = self.db.conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
                if score_count > 0:
                    print(f"\nWARNING: Current database has {score_count} score(s) recorded.")
                    print("Fetching this seed will OVERWRITE the existing database and all scores will be lost.")
                    confirm = input("Type YES to overwrite: ")
                    if confirm != 'YES':
                        os.remove(tmp_path)
                        print("Cancelled. Existing database preserved.")
                        return
            except Exception:
                pass

            # Replace database
            self.db.conn.close()
            for suffix in ('-wal', '-shm', '-journal'):
                stale = db_path + suffix
                if os.path.exists(stale):
                    os.remove(stale)
            shutil.move(tmp_path, db_path)
            self.db.connect()

            # Auto-select match
            db_matches = self.db.list_matches()
            if db_matches:
                self._switch_to_match(db_matches[0]['match_id'])

            size_kb = round(os.path.getsize(db_path) / 1024, 1)
            match_names = ', '.join(m[0] for m in matches)
            print(f"Seed loaded from master ({size_kb} KB)")
            print(f"  Match: {match_names}")
            print(f"  Ready to score!")

        except (ConnectionRefusedError, OSError) as e:
            print(f"Could not connect to master at {master_ip}:{port}")
            print(f"  Error: {e}")
            print(f"  Make sure the master's web server is running (start_web)")

    def do_send_scores(self, arg):
        """
        Upload scored database to master over WiFi: send_scores <master_ip> [port]
        Sends this device's database to the master for merging.
        Use on slave devices after scoring is complete.
        """
        args = arg.strip().split()
        if not args:
            print("Usage: send_scores <master_ip> [port] [pin]")
            return

        master_ip = args[0]
        port = args[1] if len(args) > 1 else '5000'
        override_pin = args[2] if len(args) > 2 else None
        pin = self._outgoing_pin(override_pin)

        import http.client

        # Flush WAL so the file has all data
        self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db_path = os.path.abspath(self.db.db_path)

        print(f"Uploading database to master at {master_ip}:{port}...")
        try:
            with open(db_path, 'rb') as f:
                db_data = f.read()

            # Build multipart form data
            boundary = '----PosseScoreBoundary'
            filename = os.path.basename(db_path)
            body = (
                f'--{boundary}\r\n'
                f'Content-Disposition: form-data; name="db_file"; filename="{filename}"\r\n'
                f'Content-Type: application/octet-stream\r\n\r\n'
            ).encode() + db_data + f'\r\n--{boundary}--\r\n'.encode()

            conn = http.client.HTTPConnection(master_ip, int(port), timeout=30)
            upload_headers = {
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'X-Requested-With': 'XMLHttpRequest'
            }
            if pin:
                upload_headers['X-Match-Pin'] = pin
            conn.request('POST', '/sync/upload', body=body, headers=upload_headers)
            resp = conn.getresponse()
            resp_body = resp.read().decode('utf-8', errors='replace')
            conn.close()

            if resp.status == 401:
                print("Error: Master requires its 4-digit match PIN.")
                print("  Retry: send_scores <master_ip> [port] <pin>")
            elif resp.status == 200:
                import json
                result = json.loads(resp_body)
                if result.get('ok'):
                    print(f"Scores sent to master!")
                    print(f"  Saved as: {result.get('filename', '?')} ({result.get('size_kb', '?')} KB)")
                else:
                    print(f"Error: {result.get('error', 'Unknown error')}")
            else:
                print(f"Error: Master returned {resp.status}: {resp_body}")

        except (ConnectionRefusedError, OSError) as e:
            print(f"Could not connect to master at {master_ip}:{port}")
            print(f"  Error: {e}")
            print(f"  Make sure the master's web server is running (start_web)")

    def do_pull_scores(self, arg):
        """
        Pull scored database from a slave over WiFi: pull_scores <slave_ip> [port]
        Downloads the slave's database and merges it into the current match.
        Use on the master after slaves finish scoring.
        """
        if not self.current_match_id:
            print("No match selected")
            return

        args = arg.strip().split()
        if not args:
            print("Usage: pull_scores <slave_ip> [port] [pin]")
            return

        slave_ip = args[0]
        port = args[1] if len(args) > 1 else '5000'
        override_pin = args[2] if len(args) > 2 else None
        pin = self._outgoing_pin(override_pin)

        import http.client
        import shutil

        print(f"Downloading scores from slave at {slave_ip}:{port}...")
        try:
            conn = http.client.HTTPConnection(slave_ip, int(port), timeout=15)
            if pin:
                conn.request('GET', '/sync/get_db', headers={'X-Match-Pin': pin})
            else:
                conn.request('GET', '/sync/get_db')
            resp = conn.getresponse()

            if resp.status == 401:
                conn.close()
                print("Error: Slave requires its 4-digit match PIN.")
                print("  Retry: pull_scores <slave_ip> [port] <pin>")
                return
            if resp.status != 200:
                body = resp.read().decode('utf-8', errors='replace')
                print(f"Error: Slave returned {resp.status}: {body}")
                conn.close()
                return

            # Check score count from header
            score_count = resp.getheader('X-Score-Count', '?')

            # Save to sync_uploads directory
            os.makedirs('sync_uploads', exist_ok=True)
            timestamp = datetime.now().strftime("%H%M%S")
            save_name = f"slave_{timestamp}_{slave_ip.replace('.', '_')}.db"
            save_path = os.path.join('sync_uploads', save_name)

            data = resp.read()
            conn.close()

            if not data:
                print("Error: Received empty file from slave")
                return

            with open(save_path, 'wb') as f:
                f.write(data)

            size_kb = round(len(data) / 1024, 1)
            print(f"Downloaded {save_name} ({size_kb} KB, {score_count} scores in slave DB)")

            if score_count == '0':
                print("WARNING: Slave database contains 0 scores!")
                print("  Scores may not have been saved on the tablet.")
                print("  Verify scoring on the tablet before retrying.")

            # Merge immediately
            merge = input("Merge into current match now? (Y/n) ")
            if merge.lower() in ['', 'y', 'yes']:
                self.do_merge_db(save_path)

        except (ConnectionRefusedError, OSError) as e:
            print(f"Could not connect to slave at {slave_ip}:{port}")
            print(f"  Error: {e}")
            print(f"  Make sure the slave's web server is running")

    # ========== Command Aliases ==========
    # Short aliases for frequently used commands to reduce typing

    # Setup command aliases
    def do_as(self, arg):
        """Alias for add_shooter: as <alias>"""
        return self.do_add_shooter(arg)

    def complete_as(self, text, line, begidx, endidx):
        """Autocomplete for as command"""
        return self.complete_add_shooter(text, line, begidx, endidx)

    def do_sm(self, arg):
        """Alias for select_match: sm <match_id_or_name>"""
        return self.do_select_match(arg)

    def do_cm(self, arg):
        """Alias for create_match: cm <name> <date> <num_stages>"""
        return self.do_create_match(arg)

    def do_ast(self, arg):
        """Alias for add_stage: ast <stage_number> <stage_name>"""
        return self.do_add_stage(arg)

    def do_est(self, arg):
        """Alias for edit_stage: est <stage_number> [name=...] [shots=N]"""
        return self.do_edit_stage(arg)

    def do_clm(self, arg):
        """Alias for clone_match: clm <match_id_or_name> <new_name> [new_date]"""
        return self.do_clone_match(arg)

    def do_es(self, arg):
        """Alias for edit_shooter: es <alias>"""
        return self.do_edit_shooter(arg)

    def do_ds(self, arg):
        """Alias for delete_shooter: ds <alias>"""
        return self.do_delete_shooter(arg)

    def do_rs(self, arg):
        """Alias for remove_shooter: rs <alias>"""
        return self.do_remove_shooter(arg)

    def do_ms(self, arg):
        """Alias for move_shooter: ms <alias> <new_posse>"""
        return self.do_move_shooter(arg)

    def do_cp(self, arg):
        """Alias for change_posse: cp <alias> <new_posse>"""
        return self.do_change_posse(arg)

    def do_so(self, arg):
        """Alias for set_order: so <alias> <new_order>"""
        return self.do_set_order(arg)

    def do_ro(self, arg):
        """Alias for reorder: ro"""
        return self.do_reorder(arg)

    # Scoring command alias
    def do_sc(self, arg):
        """Alias for score: sc <raw> [misses] [penalties] [bonus]"""
        return self.do_score(arg)

    def do_au(self, arg):
        """Alias for audit: au [match_id_or_name] [--limit N] [--score ID]"""
        return self.do_audit(arg)

    def do_bk(self, arg):
        """Alias for backup: bk [dest_path]"""
        return self.do_backup(arg)

    def do_rst(self, arg):
        """Alias for restore: rst <index|file> [--yes]"""
        return self.do_restore(arg)

    def do_lb(self, arg):
        """Alias for list_backups: lb"""
        return self.do_list_backups(arg)

    def complete_sc(self, text, line, begidx, endidx):
        """Autocomplete for sc command"""
        return self.complete_score(text, line, begidx, endidx)

    # Results/export aliases
    def do_res(self, arg):
        """Alias for results: res [match_id_or_name]"""
        return self.do_results(arg)

    def do_sum(self, arg):
        """Alias for summary: sum [match_id_or_name]"""
        return self.do_summary(arg)

    def do_ex(self, arg):
        """Alias for export: ex [filename]"""
        return self.do_export(arg)

    def do_ep(self, arg):
        """Alias for export_posse: ep [filename]"""
        return self.do_export_posse(arg)

    # Other aliases
    def do_ls(self, arg):
        """Alias for list: ls"""
        return self.do_list(arg)

    def do_imp(self, arg):
        """Alias for import: imp <csv_file> [match_name]"""
        return self.do_import(arg)

    def do_ad(self, arg):
        """Alias for auto_decimal: ad [on|off]"""
        return self.do_auto_decimal(arg)

    def do_aa(self, arg):
        """Alias for auto_advance: aa [on|off]"""
        return self.do_auto_advance(arg)

    # ------------------------------------------------------------------
    # LIVE SYNC (multi-tablet) — see .hermes/plans/...multi-tablet...
    # ------------------------------------------------------------------
    def do_mode(self, arg):
        """
        mode [off|slave|master]   Show or set this device's live-sync mode.
        'off'    = standalone (default): no sync, no worker thread.
        'slave'  = this tablet queues scores and drains them to a master.
        'master' = this device collects from slaves (role=master, mode=off).
        With no argument, prints the current role, mode, master URL and name.
        """
        arg = (arg or '').strip().lower()
        if arg in ('off', 'slave'):
            self.db.setSetting('live_sync_mode', arg)
            self.db.setDeviceRole('slave' if arg == 'slave' else 'standalone')
            print(f"live_sync_mode = {arg}")
            if arg == 'slave':
                import tablet_sync
                tablet_sync.start_worker(lambda: self.db, interval=10)
        elif arg == 'master':
            self.db.setDeviceRole('master')
            self.db.setSetting('live_sync_mode', 'off')
            print("role = master (collector). Start the master with the web app "
                  "or run_master.py.")
        elif not arg:
            print(f"role={self.db.getDeviceRole() or 'standalone'}  "
                  f"live_sync_mode={self.db.getSetting('live_sync_mode') or 'off'}  "
                  f"master_url={self.db.getMasterUrl() or '(unset)'}  "
                  f"name={self.db.getDeviceName()}")
        else:
            print("usage: mode [off|slave|master]")

    def do_master(self, arg):
        """
        master <url>   Set the master collector URL (e.g. http://192.168.0.200:5000).
        Blank clears it.
        """
        self.db.setMasterUrl((arg or '').strip())
        print(f"master_url = {self.db.getMasterUrl() or '(cleared)'}")

    def do_name(self, arg):
        """
        name <label>   Set this device's friendly name (shown on the master).
        With no argument, prints the current name.
        """
        if (arg or '').strip():
            self.db.setDeviceName(arg.strip())
        print(f"device_name = {self.db.getDeviceName()}")

    def do_ping(self, arg):
        """
        ping   One-shot reachability check against the master (~3s timeout).
        Prints REACHABLE with round-trip time, or UNREACHABLE with the error.
        """
        import tablet_sync
        ok = tablet_sync.ping_once(lambda: self.db)
        st = tablet_sync.get_state()
        if ok:
            print(f"master REACHABLE  rtt {st.get('ping_ms')}ms")
        else:
            print(f"master UNREACHABLE  {st.get('last_ping_err') or '(no error)'}")

    def do_diag(self, arg):
        """
        diag   Run the comms diagnostic report (works on master and slave).
        """
        import sync_diag
        print(sync_diag.run_diag(db_getter=lambda: self.db).as_text())

    def do_help(self, arg):
        """
        Show command help. Usage: help [command]

        Format: <command-spec> "description"
        Continuation lines hang under the opening quote so wrapped
        text is easy to follow. Width fits a 7-inch tablet portrait.
        """
        import textwrap

        # No hard-coded width: emit one logical line per entry and let
        # the browser wrap at its actual viewport edge. The CSS
        # white-space: pre-wrap on .terminal-output handles soft wraps
        # without injecting spurious newlines into the middle of a
        # description.
        RULER_WIDTH = 70  # only used for visual section ruler/header

        def render_entry(spec, desc):
            """
            Emit one line:   spec "description"
            No Python line wrapping. The browser wraps at the viewport
            edge if the entry is wider than the terminal.
            """
            spec = spec.rstrip()
            desc = (desc or "").strip()
            if not desc:
                print(spec)
            else:
                print(f'{spec} "{desc}"')

        if arg:
            # Detailed help for a single command — full docstring quoted.
            try:
                func = getattr(self, 'do_' + arg)
            except AttributeError:
                print(f"Unknown command: {arg}")
                return
            doc = (func.__doc__ or "").strip()
            if not doc:
                print(f"No help for '{arg}'")
                return
            # Collapse multi-line docstring into one logical string so
            # the hanging-indent renderer can rewrap it cleanly.
            body = " ".join(line.strip() for line in
                            textwrap.dedent(doc).splitlines() if line.strip())
            render_entry(arg, body)
            return

        # Categorized reference. Each entry: (command-spec, description).
        # The spec keeps short aliases and arg hints next to the name so
        # the eye reads the whole signature before the quoted summary.
        SECTIONS = [
            ("MATCH MANAGEMENT", [
                ("create_match, cm <name>",      "Create new match"),
                ("select_match, sm <id|name>",   "Select active match"),
                ("clone_match, clm <src> <new>", "Clone match (no scores)"),
                ("delete_match <id|name>",       "Delete match"),
                ("list, ls",                     "List all matches"),
                ("import, imp <file> [name]",    "Import CSV"),
                ("export, ex [file]",            "Export results to CSV"),
                ("export_posse, ep [#]",         "Export single posse"),
                ("export_text_results [file]",   "Export formatted text results"),
                ("export_email_list",            "Export email recipient list"),
                ("merge_posse <file>",           "Merge CSV scores"),
                ("seed [file]",                  "Export seed DB for slave tablets"),
                ("merge_db <db1> [db2 ...]",     "Merge slave DB(s) into master"),
                ("list_merge_db",                "List slave DBs in sync_uploads/"),
                ("export_db [file]",             "Export scored DB (offline/USB)"),
                ("import_db <file>",             "Import slave DB into sync_uploads/"),
            ]),
            ("MATCH PIN (auth lite)", [
                ("set_pin <4 digits>", "Set optional 4-digit match PIN"),
                ("clear_pin",          "Clear match PIN (web UI open)"),
                ("show_pin",           "Show whether a match PIN is set"),
            ]),
            ("NETWORK SYNC (WiFi)", [
                ("fetch_seed <ip> [port] [pin]",  "Download seed from master (slave)"),
                ("send_scores <ip> [port] [pin]", "Upload scores to master (slave)"),
                ("pull_scores <ip> [port] [pin]", "Download & merge from slave (master)"),
            ]),
            ("LIVE SYNC (multi-tablet)", [
                ("mode [off|slave|master]", "Show/set this device's sync mode"),
                ("master <url>",            "Set master collector URL (blank clears)"),
                ("name <label>",            "Set this device's friendly name"),
                ("ping",                    "One-shot reachability check to master"),
                ("diag",                    "Comms diagnostic report (master/slave)"),
            ]),
            ("SHOOTER MANAGEMENT", [
                ("add_shooter, as <alias>",    "Add shooter to posse (Tab=autocomplete)"),
                ("shadow_add_shooters <toks>", "Bulk-add from registry by #, range, alias"),
                ("shooter, s <alias|#>",       "Select shooter"),
                ("next, n [score]",            "Select next unscored shooter"),
                ("roster, r",                  "Show posse roster"),
                ("edit_shooter, es <alias>",   "Edit shooter details"),
                ("delete_shooter, ds <alias>", "Delete from current match"),
                ("remove_shooter, rs <alias>", "Remove from match"),
                ("move_shooter, ms <alias> <p>", "Move to posse"),
                ("change_posse, cp <alias> <p>", "Change posse"),
                ("shooter_swap <n1> <n2>",     "Swap two roster positions"),
                ("shooter_insert <n1> <n2>",   "Move roster# n1 to position n2"),
                ("set_order, so <n1> <n2>...", "Set shooting order"),
                ("reorder, ro [stage]",        "Reorder by entry order"),
                ("participants",               "List all match participants"),
                ("posse_leaders <posse_num>",  "Set posse leader & assistant"),
            ]),
            ("STAGE & POSSE", [
                ("stage, st <number>",        "Switch stage"),
                ("next_stage, ns",            "Advance to next stage"),
                ("add_stage, ast <#> [name]", "Add stage to match"),
                ("edit_stage, est <#> [name=.. shots=N]",
                    "Edit stage name / num_shots"),
                ("delete_stage <number>",     "Delete stage and its scores"),
                ("posse, p <number>",         "Switch posse"),
            ]),
            ("SCORING", [
                ("score, sc <raw> [m] [p] [b]",
                    "Enter score (or just type score directly)"),
                ("SDQ", "Stage Disqualification ((num_shots*5)+30)"),
                ("MDQ", "Match Disqualification (999)"),
                ("DNF", "Did Not Finish ((num_shots*5)+30)"),
                ("auto_decimal, ad [on|off]", "Toggle auto-decimal (2532->25.32)"),
                ("auto_advance, aa [on|off]", "Toggle auto-advance"),
            ]),
            ("RESULTS & EMAIL", [
                ("results, res [audit|category]", "Show match results"),
                ("summary, sum",                  "Show match summary"),
                ("audit, au [match] [--limit N] [--score ID]",
                    "Show score create/update audit trail"),
                ("send_results",                  "Email results to all participants"),
                ("send_results dry",              "Preview email (no send)"),
                ("send_results test <email>",     "Send to single test address"),
                ("set_email <user> <password>",   "Set email credentials for session"),
            ]),
            ("SHADOW REGISTRY", [
                ("shadow_list",   "List saved shooters (numbered)"),
                ("shadow_add",    "Add match shooters to registry"),
                ("shadow_add_shooters <toks>",
                    "Bulk-add registry shooters to current posse "
                    "(toks: indices 1 3 5, ranges 7-10, or aliases)"),
                ("shadow_load <csv_file>", "Load shooters from CSV into registry"),
                ("shadow_delete <alias>",  "Delete shooter from registry"),
                ("shadow_clear",           "Clear registry"),
            ]),
            ("PRINTING ([mode] = summary|full|category)", [
                ("thermal_print [mode]",   "Print to USB thermal printer (ESC/POS)"),
                ("set_thermal_printer",    "Configure USB thermal printer device"),
                ("usb_print [mode]",       "Alias for thermal_print"),
                ("set_usb_printer",        "Alias for set_thermal_printer"),
                ("bt_setup",               "Configure Bluetooth thermal printer"),
                ("bt_print [mode]",        "Print to Bluetooth thermal printer"),
                ("set_bt_printer <dev> [baud]", "Set Bluetooth device path"),
                ("test_bt_printer",        "Test Bluetooth printer connection"),
                ("cups_print [mode]",      "Print to any CUPS printer (USB/WiFi/network)"),
                ("set_cups_printer",       "Configure CUPS printer"),
                ("set_wifi_printer <name>", "Configure WiFi/network printer"),
                ("test_wifi_printer",      "Send test page to WiFi printer"),
                ("print_results... bt|wifi|file",
                    "Print via thermal/network/file"),
                ("print_and_open [mode]",  "Print to file & open share menu"),
            ]),
            ("OTHER", [
                ("init",       "Initialize database"),
                ("quit",       "Exit program"),
                ("help [cmd]", "Show help (detail for cmd)"),
            ]),
            ("BACKUP & RESTORE", [
                ("backup, bk [dest_path]", "Create a safe online DB backup"),
                ("list_backups, lb",       "List backups in backups/"),
                ("restore, rst <index|file> [--yes]",
                    "Restore a backup (makes safety copy first)"),
            ]),
            ("WEB SERVER", [
                ("start_web [port]",     "Start web scoring interface"),
                ("start_sync [port]",    "Start web server (sync-only, no scoring)"),
                ("stop_web",             "Stop web server"),
                ("web_status",           "Show web server status"),
                ("web_verbose [on|off]", "Toggle HTTP request logging"),
            ]),
        ]

        print()
        print("POSSE SCORE v2.0 — Command Reference")
        print("=" * RULER_WIDTH)
        for title, entries in SECTIONS:
            print()
            print(title)
            print("-" * RULER_WIDTH)
            for spec, desc in entries:
                render_entry(spec, desc)
        print()
        print("TIP: press Enter to see unscored shooters; Tab completes.")
        print("=" * RULER_WIDTH)

    def do_start_web(self, arg):
        """
        Start the web scoring interface: start_web [port]
        Runs Flask web server in a background thread.
        Other devices can connect via browser to score.
        Default port is 5000.
        """
        self._start_web_server(arg, sync_only=False)

    def do_start_sync(self, arg):
        """
        Start web server in sync-only mode: start_sync [port]
        Only sync/transfer routes are accessible.
        Scoring UI is disabled — tablets that browse here see a
        'sync only' message directing them to use their own app.
        Default port is 5000.
        """
        self._start_web_server(arg, sync_only=True)

    def _start_web_server(self, arg, sync_only=False):
        """Internal: start web server with optional sync-only mode"""
        try:
            from web_server import start_server_thread, is_server_running, get_local_ip, set_sync_only_mode
        except ImportError as e:
            print(f"Error: Could not import web_server module: {e}")
            print("Make sure web_server.py is in the same directory.")
            return
        
        if is_server_running():
            ip = get_local_ip()
            print(f"Web server is already running at http://{ip}:5000")
            return
        
        port = 5000
        if arg:
            try:
                port = int(arg.strip())
            except ValueError:
                print("Invalid port number. Using default 5000.")
                port = 5000

        set_sync_only_mode(sync_only)
        
        mode_label = "SYNC-ONLY" if sync_only else "SCORING"
        print(f"Starting web server on port {port} ({mode_label} mode)...")
        success, message = start_server_thread(port=port)
        
        if success:
            print()
            print("=" * 50)
            if sync_only:
                print("  WEB SYNC SERVER STARTED (sync-only)")
            else:
                print("  WEB SCORING SERVER STARTED")
            print("=" * 50)
            print(f"  URL: {message}")
            print()
            if sync_only:
                print("  Scoring UI is DISABLED on this server.")
                print("  Only seed/merge data transfers are allowed.")
            else:
                print("  Scorers can connect from phones/tablets")
                print("  using a web browser.")
            print()
            print("  Use 'stop_web' to shut down the server.")
            print("=" * 50)
        else:
            print(f"Failed to start web server: {message}")
    
    def do_stop_web(self, arg):
        """Stop the web scoring server: stop_web"""
        try:
            from web_server import stop_server, is_server_running
        except ImportError:
            print("Web server module not available.")
            return
        
        if not is_server_running():
            print("Web server is not running.")
            return
        
        stop_server()
        print("Web server stopped.")
        print("Note: Active browser sessions will lose connection.")
    
    def do_web_status(self, arg):
        """Show web server status: web_status"""
        try:
            from web_server import is_server_running, get_local_ip
        except ImportError:
            print("Web server module not available.")
            return
        
        if is_server_running():
            ip = get_local_ip()
            print()
            print("Web server: RUNNING")
            print(f"  Local:   http://localhost:5000")
            print(f"  Network: http://{ip}:5000")
            print()
        else:
            print("Web server: STOPPED")
            print("Use 'start_web' to start the web interface.")

    def do_web_verbose(self, arg):
        """
        Toggle verbose web server logging: web_verbose [on|off]
        When ON, shows all HTTP requests in the console.
        """
        try:
            import logging
            from web_server import log
        except ImportError:
            print("Web server module not available.")
            return
        
        if not arg:
            current = "ON" if log.level <= logging.INFO else "OFF"
            print(f"Web verbose logging is {current}")
            print("Usage: web_verbose [on|off]")
            return
        
        mode = arg.lower().strip()
        if mode in ['on', 'true', '1', 'yes']:
            log.setLevel(logging.INFO)
            print("Web verbose logging enabled (HTTP requests will be shown)")
        elif mode in ['off', 'false', '0', 'no']:
            log.setLevel(logging.ERROR)
            print("Web verbose logging disabled")
        else:
            print("Usage: web_verbose [on|off]")

    def do_set_wifi_printer(self, arg):
        """
        Configure WiFi/network printer: set_wifi_printer <name_or_ip>
        
        For standard printers, use the printer name as shown in your system:
          set_wifi_printer "HP LaserJet"
          set_wifi_printer 192.168.1.100
        
        The system will use 'lpr' command if available, otherwise generate
        a printable file.
        
        After setting, use: print_results wifi
        """
        import os
        import subprocess
        
        if not arg:
            # Show current config
            config_file = os.path.join(os.path.dirname(__file__) or '.', '.wifi_printer')
            if os.path.exists(config_file):
                with open(config_file, 'r') as f:
                    current = f.read().strip()
                print(f"Current printer: {current}")
            else:
                print("Printer not configured.")
            
            # Try to list available printers
            print("\nAvailable printers:")
            try:
                result = subprocess.run(['lpstat', '-p'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0 and result.stdout.strip():
                    for line in result.stdout.strip().split('\n'):
                        if line.startswith('printer'):
                            name = line.split()[1]
                            print(f"  {name}")
                else:
                    print("  (Could not list printers - lpstat not available)")
            except:
                print("  (Could not list printers)")
            
            print("\nUsage: set_wifi_printer <printer_name>")
            print("Example: set_wifi_printer HP_LaserJet")
            return
        
        printer_name = arg.strip()
        
        # Save config
        config_file = os.path.join(os.path.dirname(__file__) or '.', '.wifi_printer')
        with open(config_file, 'w') as f:
            f.write(printer_name)
        
        print(f"\nPrinter configured: {printer_name}")
        print("To print: print_results wifi")
        print("To test:  test_wifi_printer")

    def do_test_wifi_printer(self, arg):
        """
        Test network printer: test_wifi_printer
        Prints a test page using lpr command.
        """
        import os
        import subprocess
        import tempfile
        
        config_file = os.path.join(os.path.dirname(__file__) or '.', '.wifi_printer')
        if not os.path.exists(config_file):
            print("Printer not configured.")
            print("Use: set_wifi_printer <printer_name>")
            return
        
        with open(config_file, 'r') as f:
            printer_name = f.read().strip()
        
        print(f"Testing printer: {printer_name}")
        
        # Create test page
        test_content = """
=====================================
       POSSE SCORE SYSTEM
       Network Printer Test
=====================================

Printer: {printer}

If you can read this, network
printing is working!

=====================================
""".format(printer=printer_name)
        
        # Write to temp file
        with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
            f.write(test_content)
            temp_file = f.name
        
        try:
            # Try lpr first (Linux/Mac)
            result = subprocess.run(
                ['lpr', '-P', printer_name, temp_file],
                capture_output=True, text=True, timeout=30
            )
            
            if result.returncode == 0:
                print("Test page sent successfully!")
            else:
                print(f"Print error: {result.stderr}")
                print("\nTroubleshooting:")
                print("  - Check printer name with: lpstat -p")
                print("  - Make sure printer is online")
                
        except FileNotFoundError:
            print("Error: 'lpr' command not found.")
            print("The lpr command is needed for network printing.")
            print("\nAlternatives:")
            print(f"  1. Print the file manually: {temp_file}")
            print("  2. Use 'file' option: print_results_to_thermal_printer file")
            return
        except subprocess.TimeoutExpired:
            print("Error: Print command timed out.")
        except Exception as e:
            print(f"Error: {e}")
        finally:
            # Clean up temp file
            try:
                os.unlink(temp_file)
            except:
                pass

    def do_bt_setup(self, arg):
        """
        Configure Bluetooth thermal printer (MPT-II and similar): bt_setup
        Interactive setup - scans for devices and tests connection.
        """
        try:
            from bt_print_server import setup_printer
            setup_printer()
        except ImportError as e:
            print(f"Error: Could not import bt_print_server: {e}")
        except (EOFError, KeyboardInterrupt):
            print("\nBluetooth setup cancelled.")
        except Exception as e:
            print(f"Bluetooth setup error: {e}")

    def do_bt_print(self, arg):
        """
        Print results directly to Bluetooth thermal printer: bt_print [summary|full|category]
        Requires bt_setup to be run first.
        """
        try:
            match_id = self._resolve_match_arg(None)
            if not match_id:
                print("No match selected")
                return
            
            mode = "summary"
            if arg:
                a = arg.strip().lower()
                if a in ["full", "summary", "category"]:
                    mode = a
            
            try:
                from bt_print_server import (
                    load_config, format_results_escpos, send_to_printer
                )
            except ImportError:
                print("Error: bt_print_server.py not found.")
                return
            
            config = load_config()
            if not config.get('mac_address'):
                print("Printer not configured. Run: bt_setup")
                return
            
            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            
            # Build stage data for full mode
            stage_data = None
            if mode == 'full':
                stage_data = []
                for stage in stages:
                    stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
                    results_with_scores = []
                    for sr in stage_results:
                        score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
                        results_with_scores.append({
                            'alias': sr['alias'],
                            'score': score
                        })
                    stage_data.append({
                        'stage': stage,
                        'results': results_with_scores
                    })
            
            # Clean shooters
            clean_shooters = []
            for r in results:
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
                        clean_shooters.append(r['alias'])
            
            # Format and send
            escpos_data = format_results_escpos(
                match, results,
                stages=stage_data,
                mode=mode,
                clean_shooters=clean_shooters
            )
            
            print(f"Sending to {config['printer_name']}...")
            success, msg = send_to_printer(escpos_data, config)
            
            if success:
                print(f"Printed successfully! ({msg})")
            else:
                print(f"Print failed: {msg}")
        except (EOFError, KeyboardInterrupt):
            print("\nBluetooth print cancelled.")
        except Exception as e:
            print(f"Bluetooth print error: {e}")

    def do_set_bt_printer(self, arg):
        """
        Configure Bluetooth thermal printer: set_bt_printer <device_path> [baudrate]
        
        Common device paths:
          /dev/rfcomm0         - Linux after 'rfcomm bind'
          /dev/ttyUSB0         - USB-to-serial adapter
          
        For Termux on Android:
          First pair the printer in Android Bluetooth settings,
          then use: set_bt_printer /dev/rfcomm0
        
        Default baudrate is 9600. Some printers use 115200.
        
        Examples:
          set_bt_printer /dev/rfcomm0
          set_bt_printer /dev/rfcomm0 115200
        """
        import os
        
        if not arg:
            # Show current config
            config_file = os.path.join(os.path.dirname(__file__) or '.', '.bt_printer')
            if os.path.exists(config_file):
                with open(config_file, 'r') as f:
                    current = f.read().strip()
                print(f"Current Bluetooth printer: {current}")
            else:
                print("Bluetooth printer not configured.")
            print("\nUsage: set_bt_printer <device_path> [baudrate]")
            print("Example: set_bt_printer /dev/rfcomm0")
            print("\nTo find your printer:")
            print("  1. Pair printer in system Bluetooth settings")
            print("  2. On Linux: sudo rfcomm bind 0 XX:XX:XX:XX:XX:XX")
            print("  3. Device appears at /dev/rfcomm0")
            return
        
        parts = arg.strip().split()
        device = parts[0]
        baudrate = 9600
        
        if len(parts) > 1:
            try:
                baudrate = int(parts[1])
            except ValueError:
                print(f"Invalid baudrate: {parts[1]}")
                return
        
        # Check if device exists
        if not os.path.exists(device):
            print(f"Warning: Device {device} not found.")
            print("Make sure printer is paired and connected.")
            confirm = input("Save anyway? (y/N) ")
            if confirm.lower() != 'y':
                return
        
        # Save config
        config_file = os.path.join(os.path.dirname(__file__) or '.', '.bt_printer')
        with open(config_file, 'w') as f:
            f.write(f"{device}:{baudrate}")
        
        print(f"\nBluetooth printer configured: {device} @ {baudrate} baud")
        print("To print: print_results_to_thermal_printer bt")
        print("To test:  test_bt_printer")

    def do_set_thermal_printer(self, arg):
        """
        Configure USB thermal receipt printer: set_thermal_printer [device_path]
        
        Scans for USB thermal printers (/dev/usb/lp0, etc.) and saves selection.
        
        Examples:
          set_thermal_printer              Auto-detect USB thermal printer
          set_thermal_printer /dev/usb/lp0 Set specific device
        """
        import os

        config_file = os.path.join(os.path.dirname(__file__) or '.', '.thermal_printer')

        if not arg:
            if os.path.exists(config_file):
                with open(config_file, 'r') as f:
                    current = f.read().strip()
                print(f"Current thermal printer: {current}")
            else:
                print("Thermal printer not configured.")

            usb_devs = [p for p in ['/dev/usb/lp0', '/dev/usb/lp1', '/dev/usblp0', '/dev/usblp1'] if os.path.exists(p)]
            
            if usb_devs:
                print(f"\nDetected USB thermal printer(s):")
                for i, dev in enumerate(usb_devs, 1):
                    print(f"  {i}. {dev}")
                print()
                if len(usb_devs) == 1:
                    selected = usb_devs[0]
                    print(f"Auto-selected: {selected}")
                else:
                    try:
                        choice = input("Select number (or Enter to cancel): ").strip()
                        if not choice:
                            return
                        idx = int(choice) - 1
                        if idx < 0 or idx >= len(usb_devs):
                            print("Invalid selection.")
                            return
                        selected = usb_devs[idx]
                    except (ValueError, EOFError, KeyboardInterrupt):
                        print("\nCancelled.")
                        return
            else:
                print("\nNo USB thermal printers detected.")
                print("Make sure printer is plugged in and powered on.")
                print("Expected device: /dev/usb/lp0")
                print("\nManual: set_thermal_printer /dev/usb/lp0")
                return
        else:
            selected = arg.strip()

        with open(config_file, 'w') as f:
            f.write(selected)

        print(f"\nThermal printer configured: {selected}")
        print("To print: thermal_print [summary|full|category]")

    def do_set_cups_printer(self, arg):
        """
        Configure CUPS printer (USB, WiFi, or network): set_cups_printer [name]
        
        Lists available CUPS printers and lets you select one.
        Works with any printer set up in CUPS (USB, WiFi, network).
        
        Examples:
          set_cups_printer                 List and select
          set_cups_printer HP_LaserJet     Set by name
        """
        import os

        config_file = os.path.join(os.path.dirname(__file__) or '.', '.cups_printer')

        if not arg:
            if os.path.exists(config_file):
                with open(config_file, 'r') as f:
                    current = f.read().strip()
                print(f"Current CUPS printer: {current}")
            else:
                print("CUPS printer not configured.")

            printers = self._listCupsPrinters()
            if printers:
                if len(printers) == 1:
                    selected = printers[0]
                    print(f"\nAuto-selected: {selected}")
                else:
                    print("\nAvailable CUPS printers:")
                    for i, name in enumerate(printers, 1):
                        print(f"  {i}. {name}")
                    print()
                    try:
                        choice = input("Select printer number (or Enter to cancel): ").strip()
                        if not choice:
                            return
                        idx = int(choice) - 1
                        if idx < 0 or idx >= len(printers):
                            print("Invalid selection.")
                            return
                        selected = printers[idx]
                    except (ValueError, EOFError, KeyboardInterrupt):
                        print("\nCancelled.")
                        return
            else:
                print("\nNo CUPS printers found.")
                print("Make sure CUPS is running: sudo systemctl start cups")
                print("Add printers at: http://localhost:631")
                return
        else:
            selected = arg.strip()

        with open(config_file, 'w') as f:
            f.write(selected)

        print(f"\nCUPS printer configured: {selected}")
        print("To print: cups_print [summary|full|category]")

    def do_set_usb_printer(self, arg):
        """Alias for set_thermal_printer (use set_thermal_printer or set_cups_printer instead)"""
        self.do_set_thermal_printer(arg)

    def _listCupsPrinters(self):
        import subprocess
        printers = []
        try:
            result = subprocess.run(['lpstat', '-p'], capture_output=True, text=True, timeout=5)
            if result.returncode == 0 and result.stdout.strip():
                for line in result.stdout.strip().split('\n'):
                    if line.startswith('printer'):
                        name = line.split()[1]
                        printers.append(name)
        except:
            pass
        return printers

    def do_thermal_print(self, arg):
        """
        Print to USB thermal receipt printer (ESC/POS): thermal_print [summary|full|category]
        
        Sends ESC/POS data directly to USB thermal printer.
        Use set_thermal_printer to configure the device first.
        
        Examples:
          thermal_print              Summary to thermal printer
          thermal_print full         Full stage-by-stage results
          thermal_print category     Results by shooting category
        """
        try:
            match_id = self._resolve_match_arg(None)
            if not match_id:
                print("No match selected")
                return

            mode = "summary"
            if arg:
                a = arg.strip().lower()
                if a in ["full", "summary", "category"]:
                    mode = a

            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            self._usb_print_escpos(match, results, stages, mode)

        except (EOFError, KeyboardInterrupt):
            print("\nPrint cancelled.")
        except Exception as e:
            print(f"Thermal print error: {e}")

    def do_cups_print(self, arg):
        """
        Print to CUPS printer (USB, WiFi, network): cups_print [summary|full|category]
        
        Prints full-page formatted results via CUPS/lpr.
        Use set_cups_printer to configure which printer to use.
        
        Examples:
          cups_print               Summary to CUPS printer
          cups_print full          Full stage-by-stage results
          cups_print category      Results by shooting category
        """
        try:
            match_id = self._resolve_match_arg(None)
            if not match_id:
                print("No match selected")
                return

            mode = "summary"
            if arg:
                a = arg.strip().lower()
                if a in ["full", "summary", "category"]:
                    mode = a

            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            self._usb_print_cups(match, results, stages, mode)

        except (EOFError, KeyboardInterrupt):
            print("\nPrint cancelled.")
        except Exception as e:
            print(f"CUPS print error: {e}")

    def do_usb_print(self, arg):
        """Alias for thermal_print (use thermal_print or cups_print instead)"""
        self.do_thermal_print(arg)

    def _usb_print_escpos(self, match, results, stages, mode):
        """Print to USB thermal printer via ESC/POS"""
        import subprocess
        
        W = 32
        ESC = b'\x1b'
        GS = b'\x1d'
        INIT = ESC + b'@'
        CUT = GS + b'V\x00'
        BOLD_ON = ESC + b'E\x01'
        BOLD_OFF = ESC + b'E\x00'
        CENTER = ESC + b'a\x01'
        LEFT = ESC + b'a\x00'
        
        data = bytearray()
        data += INIT
        
        data += CENTER + BOLD_ON
        data += (match['match_name'] + "\n").encode('utf-8', errors='replace')
        data += (match['match_date'] + "\n").encode('utf-8', errors='replace')
        data += BOLD_OFF + LEFT
        data += ("=" * W + "\n").encode()
        
        data += BOLD_ON + b"OVERALL STANDINGS\n" + BOLD_OFF
        data += ("-" * W + "\n").encode()
        data += f"{'#':<4}{'Shooter':<16}{'Tot':>6}{'M':>3}{'P':>3}\n".encode()
        data += ("-" * W + "\n").encode()
        
        for rank, r in enumerate(results, 1):
            alias = r['alias'][:15]
            total = f"{r['match_total_time']:.2f}"
            data += f"{rank:<4}{alias:<16}{total:>6}{r['match_total_misses']:>3}{r['match_total_penalties']:>3}\n".encode()
        
        data += ("-" * W + "\n").encode()
        data += f"Shooters: {len(results)}\n".encode()
        
        if mode == "full":
            data += b"\n"
            data += BOLD_ON + b"STAGE RESULTS\n" + BOLD_OFF
            data += ("=" * W + "\n").encode()
            
            for stage in stages:
                data += b"\n"
                data += CENTER + BOLD_ON
                stage_name = stage.get('stage_name', '')
                data += f"Stage {stage['stage_number']}: {stage_name}\n".encode()
                data += BOLD_OFF + LEFT
                data += f"{'#':<4}{'Shooter':<14}{'Raw':>6}{'Tot':>8}\n".encode()
                data += ("-" * W + "\n").encode()
                
                stage_results = self.db.get_stage_results(match['match_id'], stage['stage_number'])
                for rank, sr in enumerate(stage_results, 1):
                    score = self.db.get_shooter_stage_score(match['match_id'], sr['shooter_id'], stage['stage_id'])
                    if score:
                        alias = sr['alias'][:13]
                        if score.get('is_sdq'):
                            raw_str = "SDQ"
                        elif score.get('is_dnf'):
                            raw_str = "DNF"
                        else:
                            raw_str = f"{score['raw_time']:.2f}"
                        total_str = f"{score['stage_total']:.2f}"
                        data += f"{rank:<4}{alias:<14}{raw_str:>6}{total_str:>8}\n".encode()
        
        if mode == "category":
            data += b"\n"
            data += BOLD_ON + b"CATEGORY STANDINGS\n" + BOLD_OFF
            data += ("=" * W + "\n").encode()
            
            categories = {}
            for r in results:
                cat = r.get('category') or 'Unassigned'
                if cat not in categories:
                    categories[cat] = []
                categories[cat].append(r)
            
            for cat_name in sorted(categories.keys()):
                cat_results = categories[cat_name]
                data += b"\n"
                data += BOLD_ON + f"  {cat_name.upper()}\n".encode() + BOLD_OFF
                data += f"{'#':<4}{'Shooter':<16}{'Tot':>6}{'M':>3}{'P':>3}\n".encode()
                for rank, r in enumerate(cat_results, 1):
                    alias = r['alias'][:15]
                    total = f"{r['match_total_time']:.2f}"
                    data += f"{rank:<4}{alias:<16}{total:>6}{r['match_total_misses']:>3}{r['match_total_penalties']:>3}\n".encode()
        
        clean_shooters = []
        for r in results:
            if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                    self.db.shooter_has_dq_or_dnf(match['match_id'], r['shooter_id'])):
                    clean_shooters.append(r['alias'])
        
        if clean_shooters:
            data += b"\n"
            data += BOLD_ON + b"CLEAN SHOOTERS\n" + BOLD_OFF
            data += ("-" * W + "\n").encode()
            for alias in clean_shooters:
                data += f"  {alias}\n".encode()
            data += f"Total: {len(clean_shooters)}\n".encode()
        
        data += b"\n"
        data += ("=" * W + "\n").encode()
        data += b"\n\n\n"
        data += CUT
        
        dev_path = self._find_usb_printer_device()
        if dev_path:
            import os
            config_file = os.path.join(os.path.dirname(__file__) or '.', '.thermal_printer')
            if not os.path.exists(config_file):
                with open(config_file, 'w') as cf:
                    cf.write(dev_path)
                print(f"Auto-configured thermal printer: {dev_path}")
            try:
                with open(dev_path, 'wb') as f:
                    f.write(bytes(data))
                print(f"Printed to {dev_path} successfully!")
                return
            except PermissionError:
                print(f"Permission denied on {dev_path}")
                print(f"Try: sudo chmod 666 {dev_path}")
            except Exception as e:
                print(f"Error writing to {dev_path}: {e}")
        
        try:
            from escpos.printer import Usb
            print("Scanning for USB thermal printers...")
            p = Usb(0x6868, 0x0200)
            p._raw(bytes(data))
            p.close()
            print("Printed successfully via python-escpos!")
            return
        except ImportError:
            pass
        except Exception as e:
            print(f"python-escpos error: {e}")
        
        safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
        filename = f"{safe_name}-therm.bin"
        with open(filename, 'wb') as f:
            f.write(bytes(data))
        print(f"No USB printer found. ESC/POS data saved to: {filename}")
        print("\nTo print manually:")
        print(f"  cat {filename} > /dev/usb/lp0")
        print("Or install python-escpos: pip install python-escpos pyusb")

    def _find_usb_printer_device(self):
        """Find USB printer device path"""
        import os
        config_file = os.path.join(os.path.dirname(__file__) or '.', '.thermal_printer')
        if os.path.exists(config_file):
            with open(config_file, 'r') as f:
                configured = f.read().strip()
            if os.path.exists(configured):
                return configured
        for path in ['/dev/usb/lp0', '/dev/usb/lp1', '/dev/usblp0', '/dev/usblp1']:
            if os.path.exists(path):
                return path
        return None

    def _usb_print_cups(self, match, results, stages, mode):
        """Print to standard printer via CUPS/lpr"""
        import subprocess
        import tempfile
        import os

        config_file = os.path.join(os.path.dirname(__file__) or '.', '.cups_printer')
        printer_name = None

        if os.path.exists(config_file):
            with open(config_file, 'r') as f:
                printer_name = f.read().strip()

        if not printer_name:
            printers = self._listCupsPrinters()
            if not printers:
                print("No CUPS printers found.")
                print("Try: sudo systemctl start cups")
                print("Or use without 'cups' for direct USB thermal printing.")
                return
            if len(printers) == 1:
                printer_name = printers[0]
                print(f"Auto-selected printer: {printer_name}")
            else:
                print("Available CUPS printers:")
                for i, name in enumerate(printers, 1):
                    print(f"  {i}. {name}")
                try:
                    choice = input("Select printer number: ").strip()
                    idx = int(choice) - 1
                    if idx < 0 or idx >= len(printers):
                        print("Invalid selection.")
                        return
                    printer_name = printers[idx]
                except (ValueError, EOFError, KeyboardInterrupt):
                    print("\nCancelled.")
                    return
            with open(config_file, 'w') as f:
                f.write(printer_name)
            print(f"Saved printer: {printer_name}")

        W = 70
        lines = []
        lines.append("")
        lines.append("=" * W)
        lines.append(match['match_name'].center(W))
        lines.append(match['match_date'].center(W))
        lines.append("=" * W)
        lines.append("")
        lines.append("OVERALL STANDINGS")
        lines.append("-" * W)
        lines.append(f"{'Rank':<6}{'Shooter':<25}{'Total':>10}{'Misses':>8}{'Penalties':>10}")
        lines.append("-" * W)

        for rank, r in enumerate(results, 1):
            alias = r['alias'][:24]
            total = f"{r['match_total_time']:.2f}"
            lines.append(f"{rank:<6}{alias:<25}{total:>10}{r['match_total_misses']:>8}{r['match_total_penalties']:>10}")

        lines.append("-" * W)
        lines.append(f"Total Shooters: {len(results)}")

        if mode == "full":
            lines.append("")
            lines.append("")
            lines.append("STAGE RESULTS")
            lines.append("=" * W)
            for stage in stages:
                lines.append("")
                lines.append(f"Stage {stage['stage_number']}: {stage.get('stage_name', '')}".center(W))
                lines.append(f"{'Rank':<6}{'Shooter':<20}{'Raw':>10}{'M':>5}{'P':>5}{'B':>5}{'Total':>10}")
                lines.append("-" * W)
                stage_results = self.db.get_stage_results(match['match_id'], stage['stage_number'])
                for rank, sr in enumerate(stage_results, 1):
                    score = self.db.get_shooter_stage_score(match['match_id'], sr['shooter_id'], stage['stage_id'])
                    if score:
                        alias = sr['alias'][:19]
                        if score.get('is_sdq'):
                            raw_str = "SDQ"
                        elif score.get('is_dnf'):
                            raw_str = "DNF"
                        else:
                            raw_str = f"{score['raw_time']:.2f}"
                        total_str = f"{score['stage_total']:.2f}"
                        lines.append(f"{rank:<6}{alias:<20}{raw_str:>10}{score['misses']:>5}{score['penalties']:>5}{score['bonus']:>5}{total_str:>10}")

        if mode == "category":
            lines.append("")
            lines.append("")
            lines.append("CATEGORY STANDINGS")
            lines.append("=" * W)
            categories = {}
            for r in results:
                cat = r.get('category') or 'Unassigned'
                if cat not in categories:
                    categories[cat] = []
                categories[cat].append(r)
            for cat_name in sorted(categories.keys()):
                cat_results = categories[cat_name]
                lines.append("")
                lines.append(f"  {cat_name.upper()}")
                lines.append(f"  {'-' * (W-4)}")
                lines.append(f"  {'Rank':<6}{'Shooter':<25}{'Total':>10}{'M':>6}{'P':>6}")
                for rank, r in enumerate(cat_results, 1):
                    alias = r['alias'][:24]
                    total = f"{r['match_total_time']:.2f}"
                    lines.append(f"  {rank:<6}{alias:<25}{total:>10}{r['match_total_misses']:>6}{r['match_total_penalties']:>6}")
                lines.append("")

        clean_shooters = []
        for r in results:
            if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                    self.db.shooter_has_dq_or_dnf(match['match_id'], r['shooter_id'])):
                    clean_shooters.append(r['alias'])

        if clean_shooters:
            lines.append("")
            lines.append("CLEAN SHOOTERS (No Misses/Penalties)")
            lines.append("-" * W)
            for alias in clean_shooters:
                lines.append(f"  {alias}")
            lines.append(f"Total Clean: {len(clean_shooters)}")

        lines.append("")
        lines.append("=" * W)
        lines.append("")

        with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
            for line in lines:
                f.write(line + "\n")
            temp_file = f.name

        try:
            print(f"Sending to printer: {printer_name}...")
            result = subprocess.run(
                ['lpr', '-P', printer_name, temp_file],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                print("Results sent to printer successfully!")
            else:
                print(f"Print error: {result.stderr}")
        except FileNotFoundError:
            safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
            output_file = f"{safe_name}_results.txt"
            import shutil
            shutil.copy(temp_file, output_file)
            print("'lpr' command not available.")
            print(f"Results saved to: {output_file}")
        except subprocess.TimeoutExpired:
            print("Error: Print command timed out.")
        except Exception as e:
            print(f"Print error: {e}")
        finally:
            try:
                os.unlink(temp_file)
            except:
                pass

    def do_print_and_open(self, arg):
        """
        Print results to file and open for printing: print_and_open [summary|full|category]
        
        Creates a thermal-formatted file and opens it with Android's share menu
        so you can send it to RawBT or another printing app.
        
        Requires termux-api package: pkg install termux-api
        """
        import subprocess
        import os
        
        match_id = self._resolve_match_arg(None)
        if not match_id:
            print("No match selected")
            return
        
        # Determine mode
        mode = "summary"
        if arg:
            arg_lower = arg.strip().lower()
            if arg_lower in ["full", "summary", "category"]:
                mode = arg_lower
        
        try:
            match = self.db.get_match(match_id)
            results = self.db.get_match_results(match_id)
            stages = self.db.get_match_stages(match_id)
            
            # 48mm printer = ~32 chars per line
            W = 32
            lines = []
            
            # Header
            lines.append("=" * W)
            name = match['match_name'][:W]
            lines.append(name.center(W))
            lines.append(match['match_date'].center(W))
            lines.append("=" * W)
            lines.append("")
            
            # Overall standings
            lines.append("OVERALL STANDINGS")
            lines.append("-" * W)
            lines.append(f"{'Rk':<3}{'Shooter':<17}{'Time':>7}{'M':>3}{'P':>2}")
            lines.append("-" * W)
            
            for rank, r in enumerate(results, 1):
                alias = r['alias'][:16]
                total = f"{r['match_total_time']:.2f}"
                lines.append(f"{rank:<3}{alias:<17}{total:>7}{r['match_total_misses']:>3}{r['match_total_penalties']:>2}")
            
            lines.append("-" * W)
            
            # Stage results if full mode
            if mode == "full":
                lines.append("")
                lines.append("STAGE RESULTS")
                
                for stage in stages:
                    lines.append("")
                    stage_name = f"Stage {stage['stage_number']}"
                    lines.append(stage_name.center(W))
                    lines.append(f"{'Rk':<3}{'Shooter':<15}{'Raw':>7}{'Tot':>7}")
                    lines.append("-" * W)
                    
                    stage_results = self.db.get_stage_results(match_id, stage['stage_number'])
                    
                    for rank, sr in enumerate(stage_results, 1):
                        score = self.db.get_shooter_stage_score(match_id, sr['shooter_id'], stage['stage_id'])
                        if score:
                            alias = sr['alias'][:14]
                            if score.get('is_sdq'):
                                raw_str = "SDQ"
                            elif score.get('is_dnf'):
                                raw_str = "DNF"
                            else:
                                raw_str = f"{score['raw_time']:.2f}"
                            total_str = f"{score['stage_total']:.2f}"
                            lines.append(f"{rank:<3}{alias:<15}{raw_str:>7}{total_str:>7}")
            
            # Category results
            if mode == "category":
                lines.append("")
                lines.append("CATEGORY STANDINGS")
                lines.append("=" * W)
                
                categories = {}
                for r in results:
                    cat = r.get('category') or 'Unassigned'
                    if cat not in categories:
                        categories[cat] = []
                    categories[cat].append(r)
                
                for cat_name in sorted(categories.keys()):
                    cat_results = categories[cat_name]
                    lines.append("")
                    lines.append(cat_name.upper().center(W))
                    lines.append("-" * W)
                    for rank, r in enumerate(cat_results, 1):
                        alias = r['alias'][:16]
                        total = f"{r['match_total_time']:.2f}"
                        lines.append(f"{rank:<3}{alias:<17}{total:>7}")
            
            # Clean shooters
            clean_shooters = []
            for r in results:
                if scoring_rules.cleanMatch(r['match_total_misses'], r['match_total_penalties'],
                        self.db.shooter_has_dq_or_dnf(match_id, r['shooter_id'])):
                        clean_shooters.append(r['alias'])
            
            if clean_shooters:
                lines.append("")
                lines.append("CLEAN SHOOTERS")
                lines.append("-" * W)
                for alias in clean_shooters:
                    lines.append(f"  {alias[:28]}")
            
            lines.append("")
            lines.append("=" * W)
            lines.append("")
            
            # Write to file
            safe_name = match['match_name'].replace(' ', '_').replace('/', '-')
            filename = f"{safe_name}-print.txt"
            filepath = os.path.abspath(filename)
            
            with open(filepath, 'w') as f:
                for line in lines:
                    f.write(line + "\n")
            
            print(f"Created: {filename}")
            
            # Try to open with termux-open for sharing
            try:
                result = subprocess.run(
                    ['termux-open', '--send', filepath],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    print("Opening share menu...")
                    print("Select RawBT or your printing app.")
                else:
                    # Try regular open
                    subprocess.run(['termux-open', filepath], timeout=5)
            except FileNotFoundError:
                print("\nTo auto-open, install termux-api:")
                print("  pkg install termux-api")
                print(f"\nOr manually open: {filepath}")
                print("Then share to RawBT or your printer app.")
            except Exception as e:
                print(f"\nFile ready: {filepath}")
                print("Open and share to RawBT to print.")
                
        except Exception as e:
            print(f"Error: {e}")

    def do_test_bt_printer(self, arg):
        """
        Test Bluetooth thermal printer: test_bt_printer
        Prints a test page if connected.
        """
        import os
        
        config_file = os.path.join(os.path.dirname(__file__) or '.', '.bt_printer')
        
        # Get device from config or use default
        if os.path.exists(config_file):
            with open(config_file, 'r') as f:
                config = f.read().strip()
            if ':' in config:
                device, baud_str = config.split(':', 1)
                baudrate = int(baud_str)
            else:
                device = config
                baudrate = 9600
        else:
            # Try common defaults
            for dev in ['/dev/rfcomm0', '/dev/ttyUSB0']:
                if os.path.exists(dev):
                    device = dev
                    baudrate = 9600
                    break
            else:
                print("Bluetooth printer not configured and no device found.")
                print("Use: set_bt_printer <device_path>")
                return
        
        if not os.path.exists(device):
            print(f"Error: Device {device} not found.")
            print("Make sure printer is paired and connected.")
            return
        
        print(f"Testing Bluetooth printer at {device} ({baudrate} baud)...")
        
        try:
            import serial
        except ImportError:
            print("Error: pyserial not installed.")
            print("Install with: pip install pyserial")
            return
        
        try:
            # ESC/POS commands
            ESC = b'\x1b'
            GS = b'\x1d'
            INIT = ESC + b'@'
            CUT = GS + b'V\x00'
            
            ser = serial.Serial(device, baudrate, timeout=5)
            
            # Send test page
            ser.write(INIT)
            ser.write(b"================================\n")
            ser.write(b"    POSSE SCORE SYSTEM\n")
            ser.write(b"   Bluetooth Printer Test\n")
            ser.write(b"================================\n")
            ser.write(b"\n")
            ser.write(f"Device: {device}\n".encode())
            ser.write(f"Baudrate: {baudrate}\n".encode())
            ser.write(b"\n")
            ser.write(b"If you can read this,\n")
            ser.write(b"Bluetooth printing works!\n")
            ser.write(b"\n")
            ser.write(b"================================\n")
            ser.write(b"\n\n")
            ser.write(CUT)
            
            ser.close()
            print("Test page sent successfully!")
            
        except serial.SerialException as e:
            print(f"Serial error: {e}")
            print("\nTroubleshooting:")
            print("  - Make sure printer is powered on")
            print("  - Check Bluetooth pairing in system settings")
            print("  - Try: sudo chmod 666 " + device)
        except Exception as e:
            print(f"Error: {e}")

    def do_quit(self, arg):
        """Exit the program: quit"""
        print("Goodbye!")
        return True
        
    def do_EOF(self, arg):
        """Exit on Ctrl-D"""
        print()
        return self.do_quit(arg)



def main():
    parser = argparse.ArgumentParser(description='Posse Match Scoring CLI')
    
    # Direct command arguments
    parser.add_argument('--init', action='store_true', help='Initialize the database')
    parser.add_argument('--import-csv', metavar='FILE', help='Import a CSV file')
    parser.add_argument('--match-name', help='Optional name for the imported match')
    parser.add_argument('--list', action='store_true', help='List all matches')
    parser.add_argument('--summary', metavar='MATCH_ID_OR_NAME', help='Show summary for a specific match ID or Name')
    parser.add_argument('--results', metavar='MATCH_ID_OR_NAME', help='Show detailed results (CSV) for a specific match ID or Name')
    parser.add_argument('--export', metavar='MATCH_ID_OR_NAME', help='Export results to CSV for a specific match ID or Name')
    parser.add_argument('--seed', metavar='MATCH_ID_OR_NAME', help='Export seed database for slave tablets (strips scores)')
    parser.add_argument('--seed-output', metavar='FILE', help='Output filename for --seed (default: seed_<match>.db)')
    parser.add_argument('--merge-db', nargs='+', metavar='SLAVE_DB', help='Merge slave database(s) into master for a match')
    parser.add_argument('--merge-match', metavar='MATCH_ID_OR_NAME', help='Match to merge into (used with --merge-db)')
    parser.add_argument('--interactive', action='store_true', help='Force interactive mode')

    args = parser.parse_args()
    
    # Initialize DB connection
    db = PosseScoringDB()
    
    # Helper to resolve ID/Name
    def resolve_id(arg):
        if not arg: return None
        try:
            return int(arg)
        except ValueError:
            match = db.get_match_by_name(arg)
            return match['match_id'] if match else None
    
    # Check if any direct command was executed
    command_executed = False
    
    if args.init:
        db.init_database()
        print("Database initialized.")
        command_executed = True
        
    if args.import_csv:
        try:
            match_id = db.import_practiscore_csv(args.import_csv, match_name=args.match_name)
            print(f"Imported match '{args.import_csv}' with ID: {match_id}")
        except Exception as e:
            print(f"Error importing CSV: {e}")
        command_executed = True
        
    if args.list:
        matches = db.list_matches()
        print(f"\n{'ID':<5} {'Name':<30} {'Date':<12} {'Stages':<8}")
        print("-" * 60)
        for m in matches:
            print(f"{m['match_id']:<5} {m['match_name']:<30} "
                  f"{m['match_date']:<12} {m['num_stages']:<8}")
        command_executed = True
        
    if args.summary:
        try:
            mid = resolve_id(args.summary)
            if not mid:
                print(f"Match '{args.summary}' not found.")
            else:
                results = db.get_match_results(mid)
                match = db.get_match(mid)
                if match:
                    print(f"\nResults for: {match['match_name']}")
                    print(f"{'Rank':<5} {'Shooter':<25} {'Total':<10} {'M':<5} {'P':<5}")
                    print("-" * 55)
                    for i, r in enumerate(results, 1):
                        print(f"{i:<5} {r['alias']:<25} {r['match_total_time']:<10.2f} "
                              f"{r['match_total_misses']:<5} {r['match_total_penalties']:<5}")
                else:
                    print(f"Match ID {mid} not found.")
        except Exception as e:
            print(f"Error: {e}")
        command_executed = True

    if args.results:
        # Reuse logic from shell class by instantiating it temporarily or refactoring
        # For simplicity, I'll just instantiate the shell and call the method
        shell = PosseScoringShell(db)
        shell.do_results(str(args.results))
        command_executed = True

    if args.export:
        try:
            mid = resolve_id(args.export)
            if not mid:
                print(f"Match '{args.export}' not found.")
            else:
                output = db.export_to_csv(mid)
                # Message is printed by the export_to_csv function, but we can add confirmation
        except Exception as e:
            print(f"Error exporting: {e}")
        command_executed = True

    if args.seed:
        try:
            mid = resolve_id(args.seed)
            if not mid:
                print(f"Match '{args.seed}' not found.")
            else:
                shell = PosseScoringShell(db)
                shell.current_match_id = mid
                shell.do_seed(args.seed_output or '')
        except Exception as e:
            print(f"Error creating seed: {e}")
        command_executed = True

    if args.merge_db:
        merge_match = args.merge_match
        if not merge_match:
            # Try to use the first (most recent) match
            matches = db.list_matches()
            if matches:
                merge_match = str(matches[0]['match_id'])
            else:
                print("No matches found. Use --merge-match to specify.")
        if merge_match:
            mid = resolve_id(merge_match)
            if not mid:
                print(f"Match '{merge_match}' not found.")
            else:
                shell = PosseScoringShell(db)
                shell.current_match_id = mid
                shell.do_merge_db(' '.join(args.merge_db))
        command_executed = True

    # If no direct commands were run, or if interactive mode is explicitly requested
    if not command_executed or args.interactive:
        try:
            shell = PosseScoringShell(db)
            shell.cmdloop()
        except KeyboardInterrupt:
            print("\nExiting...")
    
    db.close()

if __name__ == '__main__':
    main()
