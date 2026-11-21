# Graph review sheet (fallback, inputs: chunks)

**Semantic evaluation:** PENDING: no live model run (MISTRAL_API_KEY not set). Nothing semantic is passed.

## Deterministic checks

- Counts: {'turns': 83, 'topics': 1, 'subtopics': 1, 'cards': 23, 'contributions': 65, 'ledger_states': {'non_substantive': 13, 'processed': 70}}
- Pending or failed chunks: 0
- Chunks with no accepted contributions: 18 (reasons: {'procedural: chair calling a member or keeping order': 10, 'procedural: ritual or courtesy only': 3, "no model configured: the chair's speech is not excerpted": 5})
- Attribution/scope invariant errors: 0
- Figure-fidelity flags on model bullets: 0
- Near-duplicate category labels: {'topics': [], 'subtopics': []}

## Review sample

Tick each box after reading the speech and its contributions.

### 1. t_0075 · Andy Burnham · 2995s · 4 words · short follow-up · outside the tuning window

> Powers of Attorney Bill.

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "Powers of Attorney Bill." | “Powers of Attorney Bill.” | unsorted-speech › general-discussion | claim | uncertain |

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 2. t_0079 · Kemi Badenoch · 3016s · 4 words · short follow-up · outside the tuning window

> Friday 19th March 2027.

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "Friday 19th March 2027." | “Friday 19th March 2027.” | unsorted-speech › general-discussion | claim | uncertain |

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 3. t_0077 · Andy Burnham · 3011s · 5 words · short follow-up · outside the tuning window

> Future Generations Policy Impact Bill.

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "Future Generations Policy Impact Bill." | “Future Generations Policy Impact Bill.” | unsorted-speech › general-discussion | claim | uncertain |

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 4. t_0016 · Kemi Badenoch · 777s · 278 words · long intervention · outside the tuning window

> Mr Speaker, I'm going to cut through all this waffle. He says that he wants to give... And he says that he wants to give... He says that he wants to give young people a better life. All he is offering them is false hope, because none of the things he is saying are going to work. He keeps talking about all of the government schemes that they've got. The Youth Guarantee Scheme is a complete and total failure. Everyone out there knows it. They destroy jobs, they kill businesses, and then they offer the businesses a little money to give young people work placements. It makes no sense at all. We are not offering them false hope. We are the ones who are offering them a better plan. Yesterday, Mr S…

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "I'm going to cut through all this waffle." | “I'm going to cut through all this waffle.” | unsorted-speech › general-discussion | claim | uncertain |

Dropped: []  
Unassigned sentences: ['He says that he wants to give...', 'And he says that he wants to give...', 'He says that he wants to give young people a better life.', 'All he is offering them is false hope, because none of the things he is saying are going to work.', "He keeps talking about all of the government schemes that they've got.", 'The Youth Guarantee Scheme is a complete and total failure.', 'Everyone out there knows it.', 'They destroy jobs, they kill businesses, and then they offer the businesses a little money to give young people work placements.', 'It makes no sense at all.', 'We are not offering them false hope.', 'We are the ones who are offering them a better plan.', 'Yesterday, Mr Speaker, I spoke to a cafe owner in Waterloo.', "He said to me, I can't believe the government thinks I'm not a working person because I employ people.", 'I asked the Prime Minister earlier to clear up the confusion about who would lose out.', "He couldn't do so.", 'Let me tell him who is really losing out.', "It is people like that man, every single hard-working taxpayer out there struggling with the cost of living, who is going to have to pay higher taxes because of Labour's welfare bill.", "He didn't blame the last government, Mr Speaker.", 'He blamed this government.', 'Since Labour came into office, the cost of hiring a young person has gone up by almost £5,000 under them.', 'The best thing the Prime Minister could do to solve this crisis is to cut the jobs tax for young people.', "Why wouldn't he do it?"]

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 5. t_0018 · Kemi Badenoch · 944s · 203 words · long intervention · outside the tuning window

> Mr Speaker, I think he said the quiet part out loud when he said he'll consider it in the round. It'll probably take another ten years as well. They want to have reviews to consult, to create reports, and then they come here and say, oh, it's a landmark report. No, what it is is yet more kicking things into the long grass. We don't have ten years. We need to get jobs now. And the cheek of him to say that unemployment has gone down. He doesn't know why. It's because people have stopped looking for work. They can't get jobs, so they've moved into claiming benefits. They are no longer classified as unemployed. And that is because of this Labour government. Across Britain, Mr Speaker, we are wat…

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "I think he said the quiet part out loud when he said he'll consider it in the round." | “I think he said the quiet part out loud when he said he'll consider it in the round.” | unsorted-speech › general-discussion | claim | uncertain |

Dropped: []  
Unassigned sentences: ["It'll probably take another ten years as well.", "They want to have reviews to consult, to create reports, and then they come here and say, oh, it's a landmark report.", 'No, what it is is yet more kicking things into the long grass.', "We don't have ten years.", 'We need to get jobs now.', 'And the cheek of him to say that unemployment has gone down.', "He doesn't know why.", "It's because people have stopped looking for work.", "They can't get jobs, so they've moved into claiming benefits.", 'They are no longer classified as unemployed.', 'And that is because of this Labour government.', 'Across Britain, Mr Speaker, we are watching a lost generation of young people going straight on to welfare because jobs are disappearing.', "There are nearly 200,000 fewer vacancies under this Labour government, and he's congratulating himself that unemployment has gone down.", 'And then on Friday, the Prime Minister, as he said, will go to Brussels and sign up to 100,000 more young people coming to our country to compete for those jobs.', 'Where are those jobs supposed to come from?']

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 6. t_0020 · Kemi Badenoch · 1096s · 195 words · long intervention · outside the tuning window

> Mr Speaker, again, I'm just going to clear up some confusion for the Prime Minister. So he said, yes, I have to, I have to. He said we do need jobs that requires growth. No, the growth is created by the businesses who create the jobs. It is business that creates growth, not government. The growth comes after the jobs. It doesn't just happen. Mr Speaker, after all these years, Labour still don't understand that there is only one way to reduce youth unemployment, and that is to make it easier for firms to hire people. And all they have done is make it harder and harder for firms to hire people. The government is in a mess on welfare, because the same people who led the welfare rebellion agains…

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "again, I'm just going to clear up some confusion for the Prime Minister." | “again, I'm just going to clear up some confusion for the Prime Minister.” | unsorted-speech › general-discussion | claim | uncertain |

Dropped: []  
Unassigned sentences: ['So he said, yes, I have to, I have to.', 'He said we do need jobs that requires growth.', 'No, the growth is created by the businesses who create the jobs.', 'It is business that creates growth, not government.', 'The growth comes after the jobs.', "It doesn't just happen.", "Mr Speaker, after all these years, Labour still don't understand that there is only one way to reduce youth unemployment, and that is to make it easier for firms to hire people.", 'And all they have done is make it harder and harder for firms to hire people.', 'The government is in a mess on welfare, because the same people who led the welfare rebellion against Keir Starmer are now in charge.', 'The same people who think social security is more important than national security.', "So let's see how they're doing.", 'Today we learn that energy bills are going up by 26%.', 'Inflation is up.', 'Interest rates are up.', "Young people aren't working.", "Isn't the truth, Mr Speaker, that it is the Labour Party and this Labour government that isn't working?"]

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 7. t_0001 · Unknown (speaker_4) · 146s · 6 words · sparse speech / unknown speaker · outside the tuning window

> Question number one, sir. Prime Minister.

Ledger: [('non_substantive', 'procedural: ritual or courtesy only')]

_No contributions._

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 8. t_0003 · Unknown (speaker_4) · 178s · 191 words · sparse speech / unknown speaker · outside the tuning window

> Thank you, Mr Speaker. David Evanut was on the Education Select Committee with me when I first was elected. A really kind man. I'm very fond of him and I send my heartfelt condolences to his family. And also, might I add, we should pay our condolences to the family of John Pardo, who passed away this week, who served North Cornwall and the Liberal movement so proudly for many years. Mr Speaker, every year, more than 600 people with cancer in South Cumbria have to make debilitating round trips every day for weeks on end, maybe four hours a day, to the nearest radiotherapy centre in Preston. We have the worst access to radiotherapy in the whole of England, and therefore many of my constituents…

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "David Evanut was on the Education Select Committee with me when I first was elected." | “David Evanut was on the Education Select Committee with me when I first was elected.” | unsorted-speech › general-discussion | claim | uncertain |

Dropped: []  
Unassigned sentences: ['A really kind man.', "I'm very fond of him and I send my heartfelt condolences to his family.", 'And also, might I add, we should pay our condolences to the family of John Pardo, who passed away this week, who served North Cornwall and the Liberal movement so proudly for many years.', 'Mr Speaker, every year, more than 600 people with cancer in South Cumbria have to make debilitating round trips every day for weeks on end, maybe four hours a day, to the nearest radiotherapy centre i', 'We have the worst access to radiotherapy in the whole of England, and therefore many of my constituents die before their time tragically.', "But the answer is obvious, and it's to open a satellite radiotherapy unit at the Westmoreland General Hospital in Kendal.", 'Will the Prime Minister agree to meet with me and local cancer patients and clinicians to help us achieve this long overdue investment so that people who suffer from cancer in South Cumbria can have s']

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed

### 9. t_0005 · Unknown (speaker_6) · 279s · 113 words · sparse speech / unknown speaker · outside the tuning window

> Thank you, Mr Speaker. I was really proud recently to organise the first ever South West Norfolk Farming Conference, with more than 70 rural stakeholders meeting near to Downham Market. And it's been a difficult year for farmers, with rising input costs, wildfires and water scarcity. That has led to food productivity being increasingly unprofitable and alternative uses for land being proposed, such as AI data centres and ground-mounted solar, tragically on some of the most productive farmland. So with the EU reset and the 10-year plan on the horizon, will my honourable friend the Prime Minister commit to tackling those fundamental challenges around farm profitability and commit to domestic U…

Ledger: [('processed', 'no model configured: 1 verbatim excerpt(s)')]

| Point | Evidence | Topic › subtopic | Basis | Assignment |
|---|---|---|---|---|
| Said: "I was really proud recently to organise the first ever South West Norfolk Farming Conference, with more than 70 rural stakeholders meeting near to Downham Market." | “I was really proud recently to organise the first ever South West Norfolk Farming Conference, with more than 70 rural stakeholders meeting near to Downham Market.” | unsorted-speech › general-discussion | claim | uncertain |

Dropped: []  
Unassigned sentences: ["And it's been a difficult year for farmers, with rising input costs, wildfires and water scarcity.", 'That has led to food productivity being increasingly unprofitable and alternative uses for land being proposed, such as AI data centres and ground-mounted solar, tragically on some of the most product', 'So with the EU reset and the 10-year plan on the horizon, will my honourable friend the Prime Minister commit to tackling those fundamental challenges around farm profitability and commit to domestic ']

- [ ] No substantive contribution missed
- [ ] Topic and subtopic correct
- [ ] No duplicate category
- [ ] Speaker attribution correct
- [ ] Summary content supported by the speech
- [ ] Not pending or failed
