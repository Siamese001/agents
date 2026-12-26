#!/bin/sh
# career-fact-freeze: refuse a main whose career fact files differ from a state the owner accepted.
#
# sh, git and the system perl only (perl bounds every call, folds case and reads the label queues). Runs no
# Python and no file from a branch, and writes nothing. The owner's install command copies this file out of
# the repo; git reaches the copy through .githooks/reference-transaction.
#
#   ref-update  <state>              stdin: reference-transaction lines; checks each new main or master
#   rev         <state> <commit>     check one commit or tree
#   worktree    <state> <checkout>   refuse a modified, deleted or new untracked frozen file in a checkout
#   fingerprint <state> <commit>     print the fingerprint (used by the owner commands)
#   list        <state> <commit>     print the frozen files of a commit
#
# State folder (never inside a checkout):
#   paths     one frozen pattern per line; "!" marks an open label ledger, "~" a name tolerated while ignored,
#             "%" a label queue whose grading fields are left out of the fingerprint
#   accepted  one accepted fingerprint per line, then a free label
#   baseline  optional; the frozen file list at the last "set", used only to name what changed
#   lifted    optional; present means the freeze is off
#
# The fingerprint covers the pattern list, every matching file NAME and its content id, so an added file that
# matches a wildcard changes it. Patterns use "case" matching: "*" also crosses "/".
#
# Names are compared with case ignored, because the macOS checkout ignores it: a file committed under
# "Fact_Inventory/" lands in "fact_inventory/" on disk and the loaders read it. The whole tree is listed, a
# name inside a frozen folder under any spelling is frozen, and a commit holding two spellings of one frozen
# folder or file is refused. The checkout also folds letters outside ASCII ("reſume" opens "resume"), so a
# name holding any such letter that lands in a frozen folder once folded is refused, not matched.
#
# Grading in the labeling studio rewrites a label queue file: it stores the grade, the rank, the failure tags
# and the question status on the queue itself. A "%" file is therefore fingerprinted on its content with
# exactly those fields removed (GRADING FIELDS below), so the questions and passages stay frozen while grading
# stays possible. Numbers pass through perl's JSON reader, so two scores that differ only past the 15th
# significant digit count as equal. A "%" file that is not valid JSON is refused.
#
# What this cannot see: git reports deleting main, and pruning its loose copy after packing, with the same
# line, so a deletion is left to the signed-merge check; and git reports nothing for a rename onto a main that
# does not exist. A rename onto an existing main is reported with no new commit and is refused here. The merge
# precheck and the owner's status command check main itself and name such a main afterwards. A git command that
# turns its hooks off (-c core.hooksPath=...) never starts this check; the same two commands find it afterwards.
#
# Exit 0 accepted or lifted, 3 refused. A git or perl call that fails or outlives its bound refuses.
set -u
set -f
export GIT_OPTIONAL_LOCKS=0
# A replace ref would show this check another tree than the one main really gets.
export GIT_NO_REPLACE_OBJECTS=1

MODE="${1:-}"
STATE_DIR="${2:-}"
TARGET="${3:-}"
BOUND_S=20
PERL=/usr/bin/perl
NL='
'
TAB='	'
IFS="$NL"

refuse() {
    printf '%s\n' "[career-fact-freeze] REFUSED: $*" >&2
    exit 3
}

# Every git call goes through here: perl sets an alarm and becomes git, so an overrun dies with exit 142.
bounded() {
    "$PERL" -e 'alarm shift; exec @ARGV; exit 127' "$BOUND_S" "$@"
}

INCLUDES=""
OPEN=""
TOLERATED=""
GRADED=""
INCLUDES_LC=""
OPEN_LC=""
TOLERATED_LC=""
GRADED_LC=""

# stdin to stdout with ASCII letters lower-cased.
lower() {
    bounded "$PERL" -pe '$_ = lc'
}

load_paths() {
    [ -n "$STATE_DIR" ] || refuse "no state folder was given."
    [ -d "$STATE_DIR" ] || refuse "the state folder $STATE_DIR is missing."
    [ -x "$PERL" ] || refuse "$PERL is missing, so git calls cannot be bounded."
    [ -s "$STATE_DIR/paths" ] || refuse "the frozen path list $STATE_DIR/paths is missing or empty."
    while IFS= read -r entry || [ -n "$entry" ]; do
        case "$entry" in
            '' | '#'*) ;;
            '!'*) OPEN="$OPEN${entry#!}$NL" ;;
            '~'*) TOLERATED="$TOLERATED${entry#\~}$NL" ;;
            '%'*) GRADED="$GRADED${entry#%}$NL" ;;
            *) INCLUDES="$INCLUDES$entry$NL" ;;
        esac
    done <"$STATE_DIR/paths"
    [ -n "$INCLUDES" ] || refuse "the frozen path list $STATE_DIR/paths names no frozen entry."
    INCLUDES_LC="$(printf '%s' "$INCLUDES" | lower)" || refuse "the frozen path list could not be read (exit $?)."
    OPEN_LC="$(printf '%s' "$OPEN" | lower)" || refuse "the frozen path list could not be read (exit $?)."
    TOLERATED_LC="$(printf '%s' "$TOLERATED" | lower)" || refuse "the frozen path list could not be read (exit $?)."
    GRADED_LC="$(printf '%s' "$GRADED" | lower)" || refuse "the frozen path list could not be read (exit $?)."
    [ -n "$INCLUDES_LC" ] || refuse "the frozen path list $STATE_DIR/paths could not be lower-cased."
}

matches() { # <lower-case name> <newline-separated lower-case patterns>
    for pattern in $2; do
        # shellcheck disable=SC2254
        case "$1" in $pattern) return 0 ;; esac
    done
    return 1
}

# Sets SCOPE: the folders (or single files) a frozen name can sit in, each pattern up to its wildcard, as
# written; SCOPE_LC is the same list lower-cased. An entry with no folder before its wildcard widens the
# scope to the whole tree.
WHOLE_TREE=0
SCOPE=""
SCOPE_LC=""
scope_args() {
    SCOPE=""
    for pattern in $INCLUDES; do
        literal="${pattern%%[*?[]*}"
        if [ "$literal" = "$pattern" ]; then
            SCOPE="$SCOPE$pattern$NL"
            continue
        fi
        case "$literal" in
            */*) SCOPE="$SCOPE${literal%/*}$NL" ;;
            *) WHOLE_TREE=1 ;;
        esac
    done
    SCOPE_LC="$(printf '%s' "$SCOPE" | lower)" || refuse "the frozen scopes could not be read (exit $?)."
}

# stdin: "<meta><TAB><name>" lines of a whole tree. stdout: "<meta><TAB><name><TAB><lower-case name>" for each
# name inside a scope with case ignored, and a "!COLLIDE" line when one folder or file there has two spellings.
scope_filter() {
    # shellcheck disable=SC2086
    bounded "$PERL" -e '
        my $whole = shift @ARGV;
        my @scopes = @ARGV;
        my %spelling;
        while (my $line = <STDIN>) {
            chomp $line;
            my ($meta, $name) = split /\t/, $line, 2;
            next unless defined $name;
            my $lower = lc $name;
            my $probe = $lower;
            my $foreign = $name =~ /[\x80-\xff]/;
            if ($foreign) {
                require Encode;
                require Unicode::Normalize;
                $probe = CORE::fc(Unicode::Normalize::NFKD(Encode::decode("UTF-8", $name)));
                $probe =~ s/[\p{Mn}\p{Default_Ignorable_Code_Point}]//g;
            }
            $probe =~ s/^"//;
            my $inside = $whole;
            for my $scope (@scopes) {
                $inside = 1 if $probe eq $scope or index($probe, "$scope/") == 0;
            }
            next unless $inside;
            if ($foreign) {
                print "!UNUSUAL $name\n";
                next;
            }
            my $path = "";
            for my $part (split m{/}, $name) {
                $path = $path eq "" ? $part : "$path/$part";
                my $key = lc $path;
                if (exists $spelling{$key}) {
                    print "!COLLIDE $spelling{$key} and $path\n" if $spelling{$key} ne $path;
                } else {
                    $spelling{$key} = $path;
                }
            }
            print "$meta\t$name\t$lower\n";
        }
    ' "$WHOLE_TREE" $SCOPE_LC
}

# stdin: lines whose name starts after <count> characters. stdout: each line, a TAB, the lower-case name.
with_lower_name() { # <count>
    bounded "$PERL" -e '
        my $skip = shift @ARGV;
        while (my $line = <STDIN>) {
            chomp $line;
            next if $line eq "";
            print $line, "\t", lc(substr($line, $skip)), "\n";
        }
    ' "$1"
}

# GRADING FIELDS. stdin: a label queue (JSON). stdout: the content id of the queue with the fields grading
# writes removed: on each question (an object holding a "candidates" list) its "status", and on each candidate
# "relevance_label", "forced_rank", "failure_tags", "canonical_failure_tags" and "label_status". Anything that
# is not a JSON object or list yields the id of empty input, which callers treat as unreadable.
EMPTY_ID=""
normalized_id() {
    bounded "$PERL" -MJSON::PP -e '
        local $/;
        my $doc = JSON::PP->new->utf8->decode(scalar <STDIN>);
        sub strip {
            my ($node) = @_;
            if (ref $node eq "HASH") {
                if (ref $node->{candidates} eq "ARRAY") {
                    delete $node->{status};
                    for my $candidate (@{ $node->{candidates} }) {
                        next unless ref $candidate eq "HASH";
                        delete @{$candidate}{qw(relevance_label forced_rank failure_tags canonical_failure_tags label_status)};
                    }
                }
                strip($_) for values %$node;
            } elsif (ref $node eq "ARRAY") {
                strip($_) for @$node;
            }
        }
        strip($doc);
        print JSON::PP->new->utf8->canonical->encode($doc);
    ' 2>/dev/null | bounded git hash-object --stdin
}

empty_id() {
    [ -n "$EMPTY_ID" ] || EMPTY_ID="$(printf '' | bounded git hash-object --stdin)"
}

# stdin: scope_filter lines. stdout: "<meta><TAB><name>" for each frozen name. A name git had to quote (control
# characters, quotes, backslashes) cannot be matched safely, so it is reported and refused by the caller, as
# is a label queue that cannot be read. A label queue's content id is replaced by its normalized id.
frozen_lines() {
    empty_id
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        case "$line" in
            '!'*)
                printf '%s\n' "$line"
                continue
                ;;
        esac
        meta="${line%%"$TAB"*}"
        rest="${line#*"$TAB"}"
        name="${rest%%"$TAB"*}"
        lname="${rest#*"$TAB"}"
        case "$name" in
            '"'*)
                printf '%s\n' "!UNUSUAL $name"
                continue
                ;;
        esac
        matches "$lname" "$INCLUDES_LC" || continue
        matches "$lname" "$OPEN_LC" && continue
        if matches "$lname" "$GRADED_LC"; then
            digest="$(bounded git cat-file blob "${meta##* }" | normalized_id)"
            if [ -z "$digest" ] || [ "$digest" = "$EMPTY_ID" ]; then
                printf '%s\n' "!UNREADABLE $name"
                continue
            fi
            printf '%s\n' "${meta%% *} questions-and-passages $digest$TAB$name"
            continue
        fi
        printf '%s\n' "$meta$TAB$name"
    done
}

LISTING=""
list_rev() { # <commit or tree>
    case "$1" in '' | -*) refuse "not a commit: '$1'." ;; esac
    scope_args
    RAW="$(bounded git -c core.quotePath=false ls-tree -r "$1")" || refuse "git could not list $1 (exit $?)."
    LISTING="$(printf '%s\n' "$RAW" | scope_filter | frozen_lines)"
    case "$NL$LISTING" in
        *"$NL!UNUSUAL "*) refuse "a file with an unusual name sits in a frozen folder of $1: $LISTING" ;;
        *"$NL!COLLIDE "*) refuse "$1 spells one frozen folder or file two ways (the checkout ignores case, so both land in one place): $LISTING" ;;
        *"$NL!UNREADABLE "*) refuse "a label queue of $1 is not readable JSON: $LISTING" ;;
    esac
    [ -n "$LISTING" ] || refuse "$1 holds no frozen file at all."
}

FINGERPRINT=""
fingerprint_rev() { # <commit or tree>
    list_rev "$1"
    FINGERPRINT="$(printf '%s\n' "career-fact-freeze v2" "paths:" "$INCLUDES" "open:" "$OPEN" "tolerated:" "$TOLERATED" "graded:" "$GRADED" "files:" "$LISTING" |
        bounded git hash-object --stdin)" || refuse "git could not fingerprint $1 (exit $?)."
    [ -n "$FINGERPRINT" ] || refuse "git returned an empty fingerprint for $1."
}

is_lifted() {
    [ -f "$STATE_DIR/lifted" ]
}

# Names what differs from the last "set". Diagnostic only: the decision never reads the baseline.
explain_difference() {
    [ -s "$STATE_DIR/baseline" ] || return 0
    BASELINE="$NL$(
        while IFS= read -r entry || [ -n "$entry" ]; do printf '%s\n' "$entry"; done <"$STATE_DIR/baseline"
    )$NL"
    for line in $LISTING; do
        case "$BASELINE" in
            *"$NL$line$NL"*) ;;
            *) printf '%s\n' "[career-fact-freeze]   changed or added: ${line#*"$TAB"}" >&2 ;;
        esac
    done
    CURRENT="$NL$LISTING$NL"
    for line in $BASELINE; do
        name="${line#*"$TAB"}"
        case "$CURRENT" in
            *"$TAB$name$NL"*) ;;
            *) printf '%s\n' "[career-fact-freeze]   removed: $name" >&2 ;;
        esac
    done
}

check_rev() { # <commit or tree> <what it is>
    fingerprint_rev "$1"
    [ -s "$STATE_DIR/accepted" ] || refuse "no accepted state: $STATE_DIR/accepted is missing or empty."
    while IFS= read -r entry || [ -n "$entry" ]; do
        [ "${entry%% *}" = "$FINGERPRINT" ] && return 0
    done <"$STATE_DIR/accepted"
    explain_difference
    refuse "career facts are frozen for labeling and the frozen files of $2 match no state the owner accepted (fingerprint $FINGERPRINT). The owner can accept a branch with: career_fact_freeze_admin.py allow <branch>"
}

# stdin: reference-transaction lines "<old> <new> <ref>". Keeps the new ids of main and master. A line whose
# old and new ids are both all zeros is what git sends for a forced rename onto main ("git branch -M x main"):
# main then points at a commit this check is never shown, so it is refused. A deletion with a real old id is
# also what packing refs sends, so it is left to the signed-merge check. Runs before any state is read, so a
# transaction that does not move main never touches the state folder.
NEW_MAINS=""
UNSEEN_MAINS=""
read_ref_updates() {
    while IFS=' ' read -r old new ref; do
        case "$ref" in refs/heads/main | refs/heads/master) ;; *) continue ;; esac
        case "$new" in
            *[!0]*) NEW_MAINS="$NEW_MAINS$new ${ref#refs/heads/}$NL" ;;
            *) case "$old" in *[!0]*) ;; *) UNSEEN_MAINS="$UNSEEN_MAINS${ref#refs/heads/}$NL" ;; esac ;;
        esac
    done
}

check_ref_updates() {
    for name in $UNSEEN_MAINS; do
        refuse "career facts are frozen for labeling and this update replaces $name without naming its new commit (a forced rename onto $name), so its frozen files cannot be checked. Merge the branch through the governed merge instead."
    done
    for update in $NEW_MAINS; do
        check_rev "${update%% *}" "the new ${update#* } (${update%% *})"
    done
}

# True when a label queue differs from the last commit in its grading fields only: the committed file, the
# staged file and the working file all normalize to one id.
graded_only_change() { # <checkout> <name>
    [ -f "$1/$2" ] || return 1
    [ ! -L "$1/$2" ] || return 1
    empty_id
    want="$(bounded git -C "$1" cat-file blob "HEAD:$2" 2>/dev/null | normalized_id)"
    staged="$(bounded git -C "$1" cat-file blob ":$2" 2>/dev/null | normalized_id)"
    have="$(normalized_id <"$1/$2")"
    [ -n "$want" ] && [ "$want" != "$EMPTY_ID" ] && [ "$want" = "$staged" ] && [ "$want" = "$have" ]
}

check_worktree() { # <checkout>
    [ -d "$1" ] || refuse "the checkout $1 is missing."
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX
    scope_args
    PATHSPECS=""
    for scope in $SCOPE; do
        PATHSPECS="$PATHSPECS:(icase,literal)$scope$NL"
    done
    [ "$WHOLE_TREE" = 0 ] || PATHSPECS="."
    # shellcheck disable=SC2086
    STATUS="$(bounded git -c core.quotePath=false -c core.fsmonitor=false -c core.untrackedCache=false -C "$1" status --porcelain=v1 --no-renames \
        --untracked-files=all --ignored=matching -- $PATHSPECS)" || refuse "git could not read the status of $1 (exit $?)."
    STATUS="$(printf '%s\n' "$STATUS" | with_lower_name 3)" || refuse "the status of $1 could not be read (exit $?)."
    BAD=""
    for line in $STATUS; do
        rest="${line#???}"
        name="${rest%%"$TAB"*}"
        lname="${rest#*"$TAB"}"
        case "$name" in
            '"'*)
                BAD="$BAD$NL    unusual name: $name"
                continue
                ;;
        esac
        matches "$lname" "$INCLUDES_LC" || continue
        matches "$lname" "$OPEN_LC" && continue
        case "$line" in
            '!! '*)
                matches "$lname" "$TOLERATED_LC" && continue
                BAD="$BAD$NL    ignored by git but matched by a fact loader: $name"
                ;;
            '?? '*) BAD="$BAD$NL    new untracked file: $name" ;;
            *)
                if matches "$lname" "$GRADED_LC"; then
                    graded_only_change "$1" "$name" && continue
                    BAD="$BAD$NL    questions or passages changed, or the queue is unreadable: $name"
                    continue
                fi
                BAD="$BAD$NL    modified or deleted: $name"
                ;;
        esac
    done
    # A file marked "assume unchanged" or "skip worktree" hides its edits from status, so it is refused too.
    # shellcheck disable=SC2086
    FLAGS="$(bounded git -c core.quotePath=false -c core.fsmonitor=false -C "$1" ls-files -v -- $PATHSPECS)" ||
        refuse "git could not read the index of $1 (exit $?)."
    FLAGS="$(printf '%s\n' "$FLAGS" | with_lower_name 2)" || refuse "the index of $1 could not be read (exit $?)."
    for line in $FLAGS; do
        case "$line" in 'H '*) continue ;; esac
        rest="${line#??}"
        name="${rest%%"$TAB"*}"
        lname="${rest#*"$TAB"}"
        matches "$lname" "$INCLUDES_LC" || continue
        matches "$lname" "$OPEN_LC" && continue
        BAD="$BAD$NL    hidden from status (index flag ${line%% *}): $name"
    done
    [ -z "$BAD" ] || refuse "frozen career fact files differ from the last commit in $1:$BAD"
    # The loaders read this checkout. When it sits on a commit other than main, that commit must match an
    # accepted state too. (On main itself the answer is main's own check, so a repair of main can still merge.)
    HEAD_ID="$(bounded git -C "$1" rev-parse --verify 'HEAD^{commit}')" || refuse "git could not name the commit checked out in $1 (exit $?)."
    MAIN_ID="$(bounded git -C "$1" rev-parse --verify --quiet 'refs/heads/main^{commit}')" || MAIN_ID=""
    if [ "$HEAD_ID" != "$MAIN_ID" ]; then
        cd "$1" || refuse "the checkout $1 could not be entered."
        check_rev "$HEAD_ID" "the commit checked out in $1 ($HEAD_ID, not main)"
    fi
}

case "$MODE" in
    ref-update)
        read_ref_updates
        [ -n "$NEW_MAINS$UNSEEN_MAINS" ] || exit 0
        load_paths
        if is_lifted; then exit 0; fi
        check_ref_updates
        ;;
    rev)
        load_paths
        if is_lifted; then
            printf '%s\n' "[career-fact-freeze] lifted: not checked."
            exit 0
        fi
        check_rev "$TARGET" "$TARGET"
        ;;
    worktree)
        load_paths
        if is_lifted; then
            printf '%s\n' "[career-fact-freeze] lifted: not checked."
            exit 0
        fi
        check_worktree "$TARGET"
        ;;
    fingerprint)
        load_paths
        fingerprint_rev "$TARGET"
        printf '%s\n' "$FINGERPRINT"
        ;;
    list)
        load_paths
        list_rev "$TARGET"
        printf '%s\n' "$LISTING"
        ;;
    *)
        refuse "unknown mode '$MODE'."
        ;;
esac
exit 0
