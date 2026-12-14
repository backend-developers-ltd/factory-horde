# User Stories

What this project's users can do. Only user stories belong here; [AGENTS.md](AGENTS.md#user-stories) says what qualifies and how to write one. Setup, operations and technical reference are in [README.md](README.md).

Anyone can use the facilitator without an account. Their work is kept in their browser; once they have paid, a private link brings their project into another browser, and each build can be shown to others through its link.

## Subnet

### Following the subnet

As a visitor, I can see how the subnet's factories score, so that I know which factory builds my app and how the competition has gone over time.

- When the facilitator follows a chain, the home page shows the factory that builds my app, with its miner, its share of the incentive and its score in the latest round.
- I can see which miners won the past rounds and how often.
- A chart shows each miner's score over the past rounds and marks when a miner sent a new version of their factory; pointing at a round lists every miner's score in it.
- The latest round lists every miner with its factory, score and result, the unscored ones last, and marks its winner; miners with equal scores share a rank, and the factory in use, which builds my app, is marked as such.
- The page names the validator whose scores it shows, warns when those scores are random test scores or out of date, and refreshes on its own as new rounds arrive.
- "Try it out" opens the wizard; when I already have a project, the button reads "Continue your project" instead.

## Brief

### Choosing my technical experience level

As a user, I can tell the facilitator how technical I am, so that the factory's questions are worded in a way I understand.

- I choose exactly one level: Layman, Intermediate or Expert, each with a short description of who it is for.
- Before choosing, I can see a few example questions typical for each level.
- I cannot go on until I have chosen a level.

### Choosing the type of application

As a user, I can pick the kind of application I need, so that the factory builds the right kind of product.

- I choose exactly one type: a static website or a full-stack web app.
- Each type has a plain-language explanation that a non-technical person can follow.
- I cannot go on until I have chosen a type.

### Naming and describing the application

As a user, I can name my application and describe in my own words what I want, so that the factory has a starting point for its questions.

- I cannot start the interview while the name or the description is empty; the missing field is pointed out.
- Finishing this step hands my brief to the factory and opens the interview.
- When the factory cannot be reached, I see a clear message, nothing I wrote is lost, and I can try again.

## Interview

### Answering the factory's questions in a chat

As a user, I can answer the factory's questions one by one in a chat, so that my rough idea becomes a complete design without writing a specification.

- The whole conversation stays visible in order, and I can scroll back through it.
- When a question comes with suggested answers, I can pick one or type my own.
- While the factory prepares its next message, I can see that it is working.
- When a reply fails or takes too long, I see a clear message and can retry without retyping my answer.
- I am never asked to pay during the interview.

### Picking an answer from pictures

As a user, I can answer some of the factory's questions by picking one of the pictures it shows me, for example of how my website could look, so that I can choose what I see rather than describe it in words.

- Each choice shows its picture, its name and a short explanation, large enough to judge, and I can open the picture larger.
- Picking a choice sends its name as my answer, just like a suggested answer.
- I can still answer in my own words instead, for example to ask for something in between or for other choices.
- Earlier pictures stay in the conversation as small previews with their names, also when I read it back after paying.

### Skipping the remaining questions

As a user, I can tell the factory that I have answered enough, so that I get a plan without answering questions I cannot or do not want to answer.

- While the factory is asking questions, I can ask it to stop at any time.
- The factory then proposes a plan from what it already knows, and the earlier conversation stays visible.
- The option disappears once the factory has proposed a plan.

### Adding details after the plan is proposed

As a user, I can keep writing in the chat after the factory has proposed a plan, so that I can correct it or add something I forgot before paying.

- The factory answers with an updated plan or with follow-up questions in the same chat.
- I can tell which proposal is the current one; earlier ones are marked as replaced.
- Once I have paid, I can still read the conversation but no longer write in it.

### Changing earlier answers before paying

As a user, I can go back to any earlier step and change what I entered, so that I can fix a mistake without losing the interview.

- Until I pay, I can reopen each earlier step and see what I entered there.
- Changing an answer keeps the conversation, and the factory takes the change into account in its next message.
- Returning to a step without changing anything leaves the design and the conversation as they were.
- After payment, the earlier steps can no longer be changed.

### Learning that the factory has closed the interview

As a user, I am told clearly when the factory will not take any more messages, so that I do not write into a chat nobody answers.

- The chat is blocked with a message saying that the factory accepts no more messages.
- If the factory proposed a plan before closing, the message says that further details can be added to the description of my application, with a way to get there.
- The conversation stays readable.
- If the factory proposed a plan before closing, I can still review and pay for it, including the details I add afterwards.
- If it closed before proposing anything, I am told that there is nothing to pay for and that I can start over.

## Review and payment

### Reviewing the plan and its estimated price

As a user, I can see the final design and its estimated price before I commit, so that I know what will be built and what it will cost.

- I see the factory's short summary, the full plan and the estimated price, or a note that the factory gave no estimate.
- I always see the most recent plan; looking at it commits me to nothing.
- Until I pay, I can leave the review to change the design and come back.
- If my brief changed since the factory last saw it, I am sent back to the interview first.

### Paying with my own LLM API key

As a user, I can pay for the build with my own API key for the factory's LLM provider, so that the build runs on my own account.

- I am told that the key is not checked in advance and that providing a correct key is my responsibility.
- An empty key is rejected and no build starts.
- When I confirm, the build starts with my key.
- On the build page I can see whether the build ran on my key.
- After I submit the key, the facilitator never shows it again, not even in error messages.

### Offering only the available payment methods

As a facilitator operator, I can decide which payment methods are offered, so that methods that are not ready, or are meant for testing, never reach customers.

- Users see only the methods currently available, never a disabled one.
- Paying with a method that is no longer available is refused and starts nothing.
- By default only "Bring your own key" is available.
- When no method is available, the review says that a build cannot be ordered at the moment.

### Building free of charge for internal testing

As a team member, I can start a build without paying when I am logged in to the admin, so that I can test the whole path from brief to download without my own key.

- "Free of charge" is offered only when the operator enabled it, and only to logged-in team members.
- The build then starts at the facilitator's cost without asking for a key, and continues like any other.

## Build and delivery

### Following the build

As a user, I can see that my application is being built and how far it has got, so that I know my payment took effect.

- I see whether the build is starting, waiting, in progress, finished or failed, updating on its own.
- While the build is in progress, I see by when the factory must finish it.
- The factory's progress messages appear in order, with their times.
- When the facilitator cannot learn the state from the factory, I am told that the state is currently unknown.
- I cannot order a second build of the same design while one is under way.

### Seeing why the build failed

As a user, I am told when the factory fails to build my application and why, so that I am not left waiting.

- I see the error the factory returned, with anything resembling a secret key removed.
- No download is offered for a failed build.
- I can go back to the plan and pay again, for example with a corrected key, or change the design.

### Downloading the application with run instructions

As a user, I can download what the factory built and read how to run it, so that I receive what I paid for.

- The finished application downloads as a single zip file, as often as I like.
- Next to the download I see the factory's instructions for running it, or a short note when there are none.
- The page warns me to save the file and my links, which are shown from the moment the build starts.
- Anyone who opens the build's share link sees the build, its plan, the download and the instructions, but not my conversation.

### Opening my built website

As a user, I can open the website the factory built for me in my browser, so that I can see it without unzipping or hosting it.

- When my finished build is a website, my build page offers "Open your website" above the download, and it opens in a new tab.
- The site shows the files I can also download, starting from its home page.
- An address of the site works for an hour; after that it tells me so, and I can open the site again from my build page.
- Only I can open it from my build page; people with the build's link get the page and the download, not the site.
- A build without a home page at the top of its files offers only the download.

### Changing my finished application

As a user, I can ask the factory to change something in my finished application, so that I get what I want without describing the whole application again.

- On my build page I say in my own words what should change and pay for it the way I paid for the build; a key is asked for every change and never shown again.
- While the change is made, I follow it like the build, see what I asked for, and can still open and download the previous version.
- When the change fails or is cancelled, I see why, nothing is lost: the previous version stays my application, and I can ask again with my request still filled in.
- Every finished version stays listed with what was changed in it and when, and I can open and download each one.
- When a change cannot be made right now, for example because the factory in use cannot change applications, I am told why.

## Progress

### Keeping my draft when I leave the page

As a user, I find my progress where I left it after refreshing the page or reopening the browser, so that I do not have to repeat the wizard and the interview.

- Refreshing the wizard, or opening it again from the home page, returns me to the step I was on, with everything I entered still in place.
- The conversation is restored in full, including a reply that arrived while I was away.
- This works in the same browser on the same device; unpaid drafts are kept for 30 days of inactivity.

### Returning to my paid project

As a user, I come back to my project after leaving the page once I have paid, also from another browser, so that I never lose an application I paid for.

- After payment, the home page leads me back to my build through "Continue your project", never to an empty wizard.
- From the moment the first build starts, my build page gives me a private link; opening it in another browser shows my project there as it is here, with its conversation, its versions, the site and the way to ask for changes.
- I am told to keep the private link to myself, because whoever has it can do the same; the share link only shows a build to others.
- A browser that opens my private link leaves the project it had open; a link that is not known says so.
- The build continues while I am away, I see the state it has reached, and I am never asked to pay or to give my key again for the same build.

### Starting over

As a user, I can discard my current work and begin with an empty wizard, so that I can describe a different application.

- I am asked to confirm and told what will be discarded.
- Afterwards the wizard starts empty, the earlier conversation is gone, and the factory starts a fresh interview.
- Starting over after paying keeps the project reachable through its private link, and each build through its share link.

## Chain and factory

### Seeing which chain and factory serve me

As a user, I can see which chain the facilitator follows and which factory it uses, so that I know who answers my questions and builds my application.

- Next to the logo I see the chain, its subnet and the factory in use, or that no factory is in use.
- I can open a list of the factories on that chain, best first, with each one's share of the incentive and how recent the list is.
- My build's page, and its link, say which factory built it.
- When no factory is in use, I am told so when I write to the factory or pay, and nothing I wrote is lost.
