// main/passport_work.h
// Work mode: showing what the desktop session is doing, and answering its questions from the
// device's buttons.
//
// The device is a thin terminal here. The companion bridge owns the session; this side reads a
// small status document and turns button presses into one of a few answers. Two parts are kept
// pure so they can be host-tested: parsing that document, and the selection rules.
//
// **The status document is deliberately flat:**
//
//   {"task":"indexing","progress":42,"state":"running",
//    "question":"Which branch?","option0":"main","option1":"develop","selected":0}
//
// Options are numbered fields rather than a JSON array. That is a deliberate contract with the
// bridge, not an oversight: the device's reader is a few hundred bytes instead of a parser, and
// numbered fields need no delimiter escaping, so a branch name containing a comma or a quote
// cannot corrupt the list. Up to four options are read, which is what the panel can show with a
// highlighted row.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define PASSPORT_WORK_MAX_OPTIONS 4
#define PASSPORT_WORK_TASK_MAX    64
#define PASSPORT_WORK_QUESTION_MAX 96
#define PASSPORT_WORK_OPTION_MAX  48
#define PASSPORT_WORK_PREVIEW_MAX 96
#define PASSPORT_WORK_ACTION_MAX  32

typedef enum {
    PASSPORT_WORK_IDLE = 0,     // nothing is running
    PASSPORT_WORK_RUNNING,
    PASSPORT_WORK_WAITING,      // a question is waiting for an answer
    PASSPORT_WORK_DONE,
    PASSPORT_WORK_FAILED,
} passport_work_state_t;

typedef struct {
    char task[PASSPORT_WORK_TASK_MAX];
    char question[PASSPORT_WORK_QUESTION_MAX];
    char question_id[64];       // opaque bridge identity; never truncate
    // One line about what the computer just produced. The reply itself stays on the computer: a 240x320
    // panel cannot show an agent's answer, and trying is what made this feel impossible. The device shows
    // this line, and the owner opens the full text on the computer with an action.
    char preview[PASSPORT_WORK_PREVIEW_MAX];
    char options[PASSPORT_WORK_MAX_OPTIONS][PASSPORT_WORK_OPTION_MAX];
    // The machine name of each option, when the publisher supplied one. The device sends this back instead
    // of the label, so renaming a button in one place never breaks the program that receives the choice.
    char actions[PASSPORT_WORK_MAX_OPTIONS][PASSPORT_WORK_ACTION_MAX];
    int option_count;
    int selected;
    int progress;               // 0 to 100, or -1 when the document did not say
    passport_work_state_t state;
    bool answered;              // an answer has been sent for the current question
    // A destructive choice (see passport_work_destructive) takes two presses: the first arms it and the
    // screen says so, the second sends it. A device that lives in a pocket must not stop an agent because
    // it was sat on. Moving the selection disarms.
    bool armed;
    // How many other sessions are waiting behind this one, as the bridge counts them. 0 when it did not say.
    int pending;
} passport_work_view_t;

typedef enum {
    PASSPORT_WORK_KEY_NONE = 0,
    PASSPORT_WORK_KEY_UP,
    PASSPORT_WORK_KEY_DOWN,
    PASSPORT_WORK_KEY_CONFIRM,
} passport_work_key_t;

typedef enum {
    PASSPORT_WORK_ACT_NONE = 0,
    PASSPORT_WORK_ACT_REDRAW,      // something changed on screen
    PASSPORT_WORK_ACT_CHIME,       // the state changed in a way worth a sound
    PASSPORT_WORK_ACT_SEND_ANSWER, // post the selected option back to the bridge
} passport_work_action_t;

// What, if anything, to announce when a new document arrives.
typedef enum {
    PASSPORT_WORK_ANNOUNCE_NONE = 0,
    PASSPORT_WORK_ANNOUNCE_QUESTION,   // a question is waiting: the owner is needed
    PASSPORT_WORK_ANNOUNCE_DONE,       // the task finished
    PASSPORT_WORK_ANNOUNCE_FAILED,     // the task failed
    PASSPORT_WORK_ANNOUNCE_SPEAK,      // the owner asked for speech; not wired yet
} passport_work_announcement_t;

// Decide whether a new document deserves a sound.
//
// `changed` is the caller's judgement that something worth announcing is different — a state
// change, or a new question. `notify_mode` is the configuration's 0 silent, 1 chime, 2 speak.
// A poll runs every few seconds, so the common answer has to be "nothing": a device that beeps
// on every fetch is worse than one that never does.
passport_work_announcement_t passport_work_announce(bool changed,
                                                    passport_work_state_t current,
                                                    uint8_t notify_mode);

// Parse a status document into `view`, replacing whatever was there. A missing or malformed
// field becomes a default rather than a failure: a bridge that grows a new field, or omits one,
// must not blank the screen. Returns false only when the document has no usable task and no
// question, which is a document that says nothing.
bool passport_work_parse(const char *json, passport_work_view_t *view);

// Compare identity and full visible options, excluding local selection/acknowledgment.
bool passport_work_same_question(const passport_work_view_t *a, const passport_work_view_t *b);
// The machine name to send back for the current selection, or NULL when the publisher supplied only labels.
const char *passport_work_selected_action(const passport_work_view_t *view);
// Encode an answer without truncating or interpolating unescaped user text.
bool passport_work_answer_json(const char *question_id, const char *answer,
                               char *out, size_t out_size);
// The same, plus the machine name of the chosen action. Either field may be absent; at least one is
// required, because a message that carries neither says nothing.
bool passport_work_choice_json(const char *question_id, const char *answer, const char *action,
                               char *out, size_t out_size);

// Apply one button press. Returns what the caller should do.
passport_work_action_t passport_work_key(passport_work_view_t *view, passport_work_key_t key);

const char *passport_work_state_name(passport_work_state_t state);

// Whether an action name is one that needs the second press: stopping, cancelling, denying or undoing.
bool passport_work_destructive(const char *action);

// Whether the device is showing a question the owner can answer.
bool passport_work_awaiting_answer(const passport_work_view_t *view);
