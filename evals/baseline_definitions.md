# Larkbox network analytics: business definitions

Analyst wiki page. All data is synthetic. Larkbox is an invented parcel-locker operator in the invented region of Northmere. The page says how the business counts things. It has no queries.

## The calendar

- **As-of date.** The data ends on 30 November 2026 and the as-of date is 1 December 2026. Words such as "last month", "this quarter" and "the last 6 months" are counted back from the as-of date, never from today's clock. "Last month" is November 2026. "Last quarter" is July to September 2026.
- **Local day.** Every site runs on Dublin time. Timestamps are stored in UTC, so the day a parcel belongs to is the Dublin calendar day of its deposit time. In summer, 23:30 UTC on 1 July is half past midnight on 2 July locally. Daily, monthly and quarterly figures all use the local day of the deposit. A figure cut by UTC day will disagree with the local one.
- **Time ranges.** The end of a range is exclusive. "Q3 2026" is 1 July up to, not including, 1 October.

## What counts as a parcel

- **Deposit.** One original delivery of a parcel into a locker compartment.
- **Redelivery.** When a carrier brings a parcel back after a failed pickup, the new record points to the first one. A redelivery is not a new deposit and is left out of every count of parcels and every rate. It still takes up a compartment while it is inside, so it does count when measuring how full the lockers were.
- **Test sites.** A few sites are pilot or test sites. Their parcels and lockers are left out of every figure.
- **Picked up.** A parcel was picked up when the door sensor recorded the time the recipient opened the compartment. The status text on a parcel is typed in by an app and can disagree with the sensor: some returned parcels carry the status "collected". The sensor time is the record.
- **Returned to the carrier.** A parcel that was not picked up inside its hold window and was taken back. It has a return time.
- **Hold window.** The time a parcel may stay in a compartment. It is 48, 72 or 96 hours depending on the site type. It ends at the expiry time of the parcel.
- **Resolved parcel.** A parcel whose hold window ended on or before the as-of date. A parcel that is still inside its hold window is neither picked up nor returned yet, so it is not counted in any rate.

## Measures

- **Parcels deposited.** The number of deposits, counted on the local day of the deposit.
- **Parcels collected.** The number of those deposits that were picked up, also counted on the local day of the deposit and not on the day of pickup.
- **Pickup rate.** Picked-up parcels divided by resolved parcels. A recent month therefore rests on fewer parcels than an older one, because the latest deposits are still inside their hold window.
- **Return-to-carrier rate.** Parcels returned to the carrier divided by resolved parcels.
- **Dwell time.** The hours from deposit to pickup, for picked-up parcels only. Report the median. A small share of parcels stays for days, which pulls the average far above what a typical recipient does, and in this data the mean is roughly three times the median.
- **Lockers in service.** The lockers installed on or before a given day and not decommissioned on or before it. For a period the count is taken on the last local day of the period.
- **Lockers with deposits.** The number of distinct lockers that received at least one original delivery in the period.
- **Utilisation.** The share of compartment-days that were occupied. A compartment-day is one compartment on one local day. It counts only when the locker was in service that day. It is occupied if any parcel, a redelivery included, was inside the compartment at any time that day. A parcel that has been neither picked up nor returned is taken to be inside until the as-of date. Utilisation divides by the in-service compartment-days, not by every compartment ever installed, because lockers are installed and removed during a period.

## Sizes

A carrier declares a size for each parcel, and each compartment has its own physical size. The two are different facts and differ for a few parcels in a hundred. "By parcel size" means the declared size. "By compartment size" means the size of the door used.

## Words people use loosely

- "Active lockers" is used for lockers in service and also for lockers with deposits. They are different numbers.
- "Busy" is used for utilisation and also for the number of parcels deposited.
- "Usage" is used for utilisation and also for the number of parcels deposited.
- "Performance" is used for the pickup rate and also for the return-to-carrier rate.
- "Volume" is used for parcels deposited and also for parcels collected.
